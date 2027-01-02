"""The Chrome extension for sites the app does not open itself (Workday, Lever...): the app decides every answer, the
extension only types it in. The page part runs in a real headless Chrome on made-up forms."""
import json
import unittest
from pathlib import Path
from unittest import mock

from jobsearch.agents import extension as ext, formfill
from tests.test_web_forms import Forms as _Forms

ROOT = Path(__file__).resolve().parents[1]
ANSWERS = {"first_name": "Alex", "email": "alex@example.org", "us_sponsorship": "Yes", "gender": "Woman", "start_date": "05/15/2027",
           "communities": "Neurodiverse", "github": "https://github.com/example"}
JOB = "https://org-a.wd5.myworkdayjobs.com/en-US/careers/job/Exampletown/Research-Intern_R123"


def q(label, kind="text", **kw):
    return {"label": label, "kind": kind, **kw}


class Amazon(unittest.TestCase):
    def test_old_and_new_addresses_are_one_job(self):
        old, new = "https://www.amazon.jobs/en/jobs/10000001/2027-intern-uk", "https://atoz.amazon/en-us/jobs/job/10000001"
        form = "https://atoz.amazon.work/en-us/jobs-new/applications/10000001/apply?x=1"
        for a in (old, "https://www.amazon.jobs/jobs/10000001/apply", new):
            for b in (old, new, form):
                self.assertTrue(ext.works_on(b) and ext.same_job(a, b), (a, b))
            self.assertFalse(ext.same_job(a, form.replace("10000001", "1000000")))
        self.assertFalse(ext.works_on("https://atoz-login.amazon.work/authenticate"))               # signing in is the owner's
        self.assertFalse(ext.works_on("https://atoz.amazon.evil.example/en-us/jobs/job/10000001"))


class Decide(unittest.TestCase):
    def ask(self, f, **kw):
        return ext.reply(f, ANSWERS, **{"learned": {"favourite editor": "Vim"}, "why": "I like meshes.", "project": "I built a renderer.", "org": "Org A", **kw})

    def test_texts(self):
        for f, want in ((q("First Name*"), {"text": "Alex"}), (q("Email Address"), {"text": "alex@example.org"}), (q("Favourite editor"), {"text": "Vim"}),
                        (q("Why do you want to work here?", "long"), {"text": "I like meshes."}), (q("Mother's maiden name"), None),
                        (q("Why do you want to work here?", "long", max=5), None), (q("Earliest start date", "date"), {"text": "05/15/2027"})):
            self.assertEqual(self.ask(f), want, f)

    def test_menus_open_first_then_choose_in_the_forms_words(self):
        visa = "Will you require sponsorship to work in the United States?"
        self.assertEqual(self.ask(q(visa, "menu")), {"open": True})
        self.assertEqual(self.ask(q(visa, "menu", options=["Select One", "Yes", "No"])), {"pick": [1]})
        self.assertEqual(self.ask(q("Gender", "menu", options=["Male", "Female"])), {"pick": [1]})
        self.assertIsNone(self.ask(q("Gender", "menu", options=["A", "B"])))
        self.assertIsNone(self.ask(q("Will you require sponsorship?", "menu")))         # which country? hers to answer
        self.assertIsNone(self.ask(q("I agree to the terms", "choice", options=["I agree"])))

    def test_phone_with_a_separate_country_code(self):
        a = {"phone": "+1 (000) 555-0100", "phone_code": "+1", "country": "United States"}
        tell = lambda f, **kw: ext.reply(f, a, learned={}, why="", project="", org="", **kw)
        self.assertEqual(tell(q("Phone Number")), {"text": "+1 (000) 555-0100"})
        self.assertEqual(tell(q("Phone Number"), code_apart=True), {"text": "0005550100"})
        self.assertIsNone(tell(q("Phone Extension"), code_apart=True))
        codes = ["Canada (+1)", "Bahamas (+1242)", "United States of America (+1)"]
        self.assertEqual(tell(q("Country Phone Code", "menu", options=codes)), {"pick": [2]})
        self.assertIsNone(tell(q("Country Phone Code", "menu", options=codes[:2])))

    def test_search_boxes_only_for_the_country(self):
        a = {"phone_code": "+1", "country": "United States", "github": "x"}
        tell = lambda label: ext.reply(q(label, "search"), a, learned={}, why="", project="", org="")
        self.assertEqual([tell("Country Phone Code"), tell("Country"), tell("Github")], [{"search": "United States"}] * 2 + [None])
        self.assertIsNone(ext.reply(q("Country", "search"), {}, learned={}, why="", project="", org=""))
        for names, want in ((["United States Minor Outlying Islands", "United States of America"], {"pick": [1]}), (["Canada"], None)):
            self.assertEqual(ext.reply(q("Country", "menu", options=names), a, learned={}, why="", project="", org=""), want)

    def test_dates_with_only_a_month_and_a_year(self):
        a = {"graduation": "May 2030"}
        tell = lambda kind: ext.reply(q("Expected graduation date", kind), a, learned={}, why="", project="", org="")
        self.assertEqual((tell("text"), tell("date")), ({"text": "May 2030"}, {"text": "05//2030"}))

    def test_search_boxes_for_school_place_and_citizenship(self):
        a = {"school": "Example University", "citizenship": "Czech Republic", "location": "Springfield, RI, United States", "city": "Springfield"}
        tell = lambda label, kind="search", **kw: ext.reply(q(label, kind, **kw), a, learned={}, why="", project="", org="")
        self.assertEqual([tell(x) for x in ("School or University", "Country of Citizenship", "Current location")],
                         [{"search": "Example University"}, {"search": "Czech Republic"}, {"search": "Springfield"}])
        self.assertEqual(tell("Current location", "menu", options=["Springfield, OH, USA", "Springfield, RI, USA"]), {"pick": [1]})

    def test_a_searched_list_never_falls_back_to_other(self):
        f = q("School or University", "menu", options=["Aalborg University", "Other"])
        tell = lambda f: ext.reply(f, {"school": "Example University"}, learned={}, why="", project="", org="")
        self.assertEqual((tell(f), tell({**f, "searched": True})), ({"pick": [1]}, None))       # the rest may still be loading

    def test_personio_jobs(self):
        job = "https://org-a.jobs.personio.com/job/1234567"
        self.assertTrue(ext.works_on(job) and ext.works_on(job.replace(".com", ".de")))
        self.assertTrue(ext.same_job(job, job + "/apply?language=en"))
        for other in (job.replace("org-a", "org-b"), job.replace("1234567", "1234568")):
            self.assertFalse(ext.same_job(job, other + "/apply"), other)

    def test_company_and_title_of_a_new_posting(self):
        from jobsearch.agents.scout_fetch import _names
        for url, title, want in (("https://jobs.smartrecruiters.com/OrgAlpha1/744-x", "Org-Alpha Vision Intern (m/f/d) | SmartRecruiters", ("Org-Alpha", "Vision Intern (m/f/d)")),
                                 ("https://jobs.smartrecruiters.com/other/744", "Vision Intern | SmartRecruiters", ("Other", "Vision Intern")),
                                 ("https://www.amazon.jobs/en/jobs/1/x", "SDE Intern - 2027 - Job ID: 1 | Amazon.jobs", ("Amazon", "SDE Intern - 2027")),
                                 ("https://atoz.amazon/en-us/jobs/job/1", "SDE Intern - 2027 - Job ID: 1 | AtoZ Amazon", ("Amazon", "SDE Intern - 2027")),
                                 ("https://org-a.jobs.personio.de/job/1", "Vision Intern | Jobs at Org A", ("Org A", "Vision Intern")),
                                 ("https://www.ycombinator.com/companies/org-a/jobs/x1-y", "Intern at Large at Org A | Y Combinator", ("Org A", "Intern at Large")),
                                 ("https://example.org/job", "Vision Intern", ("", "Vision Intern"))):
            self.assertEqual(_names(url, title), want)

    def test_files(self):
        for label, want in (("Resume/CV", {"file": "cv"}), ("Cover Letter", {"file": "letter"}), ("Transcript", {"file": "transcript"}), ("Portfolio", None)):
            self.assertEqual(self.ask(q(label, "file")), want)


class Api(_Forms):
    ORIGIN = {"origin": ext.ORIGIN, "sec-fetch-site": "cross-site"}

    def setUp(self):
        super().setUp()
        self.conn.execute("UPDATE opportunities SET url = ? WHERE id = ?", (JOB, self.opp))
        self.conn.execute("UPDATE rundown_items SET why = 'I like meshes.' WHERE id = ?", (self.item,))
        self.conn.commit()
        formfill.save_answers(ANSWERS)

    def post(self, path="answers", headers=None, **body):
        body = {"url": JOB + "/apply/applyManually", "text": "Apply here.", "fields": [q("First Name"), q("Why this job?", "long")], **body}
        return self.forms_client().post(f"/ext/{path}", json=body, headers=self.ORIGIN if headers is None else headers)

    def test_only_this_extension_may_ask(self):
        for h in ({}, {"origin": "https://evil.example", "sec-fetch-site": "cross-site"}, {"origin": "chrome-extension://" + "a" * 32},
                  {"origin": "null"}, {"sec-fetch-site": "none"}):
            self.assertEqual(self.post(headers=h).status_code, 403, h)
            self.assertEqual(self.post("file", headers=h, which="cv").status_code, 403, h)
        r = self.forms_client().post(f"/today/job/{self.item}/applied", headers=self.ORIGIN)
        self.assertEqual(r.status_code, 403)                               # and it may do nothing else in the app

    def test_answers_and_files_of_the_job_on_the_page(self):
        r = self.post().json()
        self.assertEqual(r["answers"], [{"text": "Alex"}, {"text": "I like meshes."}])
        self.assertIn("Org A", r["job"])
        f = self.post("file", which="cv")
        self.assertEqual((f.status_code, f.content), (200, b"docx"))
        self.assertEqual(self.post("file", which="../x").status_code, 404)

    def test_typed_answers_are_kept_and_used_again(self):
        r = self.post("typed", fields=[q("Do you drive?", value="Yes"), q("First Name", value="Sam"), q("I agree to the terms", "choice", value="Yes")])
        self.assertEqual(r.json(), {"kept": 2})
        self.assertEqual(formfill.load_learned(), {"do you drive": "Yes", "first name (for Org A)": "Sam"})
        self.assertEqual(self.post(fields=[q("Do you drive?"), q("First Name")]).json()["answers"], [{"text": "Yes"}, {"text": "Sam"}])
        self.assertEqual(self.post("typed", headers={}, fields=[]).status_code, 403)

    def test_a_box_nothing_fits_is_written_in_the_background(self):
        import time
        from jobsearch.agents import formwrite
        with mock.patch.object(formwrite, "write", return_value=("I built a mesh tool.", True)):
            r = self.post(fields=[q("First Name"), q("Which tools have you built?", "long"), q("What salary do you want?", "long")]).json()
            self.assertEqual((r["answers"], r["writing"]), ([{"text": "Alex"}, None, None], [1]))
            for _ in range(50):
                if formfill.load_learned():
                    break
                time.sleep(0.1)
        r = self.post(fields=[q("Which tools have you built?", "long")]).json()
        self.assertEqual((r["answers"], r["writing"]), ([{"text": "I built a mesh tool."}], []))

    def test_current_company_fits_the_open_job(self):
        formfill.save_answers({"company": "Center C", "company_rights": "Group R"})
        self.assertEqual(self.post(fields=[q("Current company")]).json()["answers"], [{"text": "Center C"}])
        with mock.patch.object(formfill, "for_job", return_value={"company": "Group R"}):
            self.assertEqual(self.post(fields=[q("Current company")]).json()["answers"], [{"text": "Group R"}])

    def test_tells_which_version_is_on_disk(self):
        on_disk = json.loads((ROOT / "extension" / "manifest.json").read_text(encoding="utf-8"))["version"]
        self.assertEqual(self.post("version").json(), {"version": on_disk})
        self.assertEqual(self.post("version", headers={}).status_code, 403)

    def test_phone_box_next_to_a_country_code_box(self):
        formfill.save_answers({"phone": "+1 (000) 555-0100", "phone_code": "+1"})
        for code in ("text", "search", "menu"):
            r = self.post(fields=[q("Country Phone Code", code), q("Phone Number*")]).json()
            self.assertEqual(r["answers"][1], {"text": "0005550100"}, code)

    def test_an_unknown_job_gets_only_the_saved_answers(self):
        other = JOB.replace("R123", "R1234") + "/apply"
        r = self.post(url=other).json()
        self.assertEqual((r["answers"], r["job"]), ([{"text": "Alex"}, None], ""))
        self.assertEqual(self.post("file", url=other, which="cv").status_code, 404)

    def test_a_statement_about_ai_is_hers(self):
        f = {"label": "I certify that I did not use AI in this application", "kind": "choice", "options": ["Yes"], "required": True}
        self.assertIsNone(ext.reply(f, {"consent": "Yes"}, learned={formfill._ask(f["label"], ""): "Yes"}, why="", project="", org=""))

    def test_no_ai_is_filled_in_and_flagged(self):
        rule = "Please do not use AI to write your application."
        usual = self.post().json()["answers"]
        r = self.post(text=rule).json()
        self.assertEqual(r["answers"], usual)
        self.assertIn(rule[:-1], r["note"])
        self.conn.execute("UPDATE opportunities SET posting_text = ? WHERE id = ?", (rule, self.opp))
        self.conn.commit()
        r = self.post().json()
        self.assertEqual(r["answers"], usual)
        self.assertIn("not to use AI", r["note"])

    def test_a_changed_letter_is_not_uploaded(self):
        self.verdict = "stale"
        self.assertEqual(self.post().json()["answers"], [{"text": "Alex"}, None])
        self.assertEqual(self.post("file", which="cv").status_code, 404)


    def test_today_points_to_the_extension(self):
        page = self.forms_client().get("/today").text
        self.assertIn("the Chrome extension fills it in", page)
        self.assertIn(f'href="{JOB}"', page)


for _name in [n for n in dir(_Forms) if n.startswith("test_")]:
    setattr(Api, _name, None)           # only its setUp is wanted here
del _Forms

WORKDAY = """<h2>My Information</h2><input type="file" id="hidden" style="display:none">
<div data-automation-id="formField-first"><label for="a">First Name*</label><input id="a"></div>
<div data-automation-id="formField-mail"><label for="b">Email Address</label><input id="b" value="mine@example.org"></div>
<div data-automation-id="formField-visa"><label for="v">Will you require sponsorship to work in the United States?</label>
  <button id="v" type="button" aria-haspopup="listbox">Select One</button></div>
<div data-automation-id="formField-odd"><label for="o">Mother's maiden name*</label><input id="o"></div>
<div data-automation-id="formField-date"><label>Earliest start date</label><input data-automation-id="dateSectionMonth-input">
  <input data-automation-id="dateSectionDay-input"><input data-automation-id="dateSectionYear-input"></div>
<fieldset data-automation-id="formField-g"><legend>Gender</legend><input type="radio" name="g" id="g1"><label for="g1">Male</label>
  <input type="radio" name="g" id="g2"><label for="g2">Female</label></fieldset>
<div role="group" aria-labelledby="cvh"><h4 id="cvh">Resume/CV</h4><input type="file" data-automation-id="file-upload-input-ref" style="display:none"></div>
<button id="next" type="button" onclick="window.nexts=(window.nexts||0)+1">Next</button>
<script>v.onclick = () => { const l = document.createElement("ul"); l.setAttribute("role", "listbox");
  for (const t of ["Select One", "Yes", "No"]) { const o = document.createElement("li"); o.setAttribute("role", "option"); o.textContent = t;
    o.onclick = () => { v.textContent = t; l.remove(); }; l.append(o); } document.body.append(l); };</script>"""

LEVER = """<form><ul><li class="application-question"><label><div class="application-label">Resume/CV</div><input type="file" name="resume"></label></li>
<li class="application-question"><label><div class="application-label">GitHub URL</div><input name="urls[GitHub]"></label></li>
<li class="application-question"><div class="application-label">Will you require sponsorship to work in the United States?</div>
  <label><input type="radio" name="c" value="Yes"><span>Yes</span></label><label><input type="radio" name="c" value="No"><span>No</span></label></li>
<li class="application-question"><label><div class="application-label">Gender</div><select name="eeo"><option value="">Select ...</option><option>Male</option><option>Female</option></select></label></li>
</ul><button type="submit">Submit application</button></form>"""


PERSONIO = """<form><fieldset><div role="group" aria-labelledby="nl"><span id="nl">Name* (required)</span>
<div class="DynamicForm_halfWidth__a"><label for="field-first_name">First</label><input id="field-first_name" type="text"></div>
<div class="DynamicForm_halfWidth__a"><label for="field-last_name">Last</label><input id="field-last_name" type="text"></div></div>
<div class="DynamicForm_halfWidth__a"><div class="DynamicForm_fieldWrapper__b"><label for="field-available_from">Available from* (required)</label><input id="field-available_from" type="text"></div></div>
<div class="DynamicForm_halfWidth__a"><div class="DynamicForm_fieldWrapper__b" id="odd"><label for="o">Mother's maiden name</label><input id="o" type="text"></div></div>
<div role="group" aria-labelledby="c1"><div id="c1">CV* (required)</div><button type="button">Add file</button><input id="cv" type="file" style="display:none"></div>
<div role="group" aria-labelledby="c2"><div id="c2">Cover letter (Optional)</div><button type="button">Add file</button><input id="letter" type="file" style="display:none"></div>
<div role="group" aria-labelledby="c3"><div id="c3">Other (Optional)</div><button type="button">Add file</button><input id="other" type="file" style="display:none"></div>
<button type="submit" onclick="window.sent=1; return false">Submit Application</button></fieldset></form>"""


def _spl(tag, id_, label, control, extra=""):
    return f'<{tag} id="{id_}" {extra}><template shadowrootmode="open"><label for="{id_}">{label}</label>{control}</template></{tag}>'


def _box(id_, label, kind="text"):
    return _spl("spl-input", id_, label, f'<input id="{id_}" type="{kind}">')


# A SmartRecruiters form in French: every box is inside a shadow root, the place and the phone two levels deep.
SMART_CODE = "00000000-aaaa-4bbb-8ccc-000000000001"
SMART = "".join([
    '<spl-dropzone data-test="apply-with-resume-container"><template shadowrootmode="open"><label>Choisissez un fichier</label><input id="auto" type="file"></template></spl-dropzone>',
    _box("first-name-input", "Pr\u00e9nom*"), _box("last-name-input", "Nom*"), _box("email-input", "E-mail*", "email"), _box("confirm-email-input", "Confirmez votre e-mail*", "email"),
    """<spl-autocomplete data-test="location-autocomplete"><template shadowrootmode="open"><spl-input id="c"><template shadowrootmode="open">
<label for="c">Ville*</label><input id="c" role="combobox" oninput="const l = this.getRootNode().host.getRootNode().querySelector('div');
l.innerHTML = this.value ? '<p role=option>Springfield, OH, United States</p><p role=option>Springfield, RI, United States</p>' : '';
for (const o of l.children) o.onclick = () => { this.value = o.innerText; l.innerHTML = '' }"></template></spl-input><div></div></template></spl-autocomplete>""",
    """<spl-phone-field><template shadowrootmode="open"><button role="combobox" aria-haspopup="listbox" aria-label="Code pays">+33</button>"""
    + _box("t", "Num\u00e9ro de t\u00e9l\u00e9phone", "tel") + "</template></spl-phone-field>",
    _box("facebook-input", "Facebook"),
    '<div data-test="resume-upload-container"><spl-dropzone data-test="resume-upload"><template shadowrootmode="open"><label>Choisissez un fichier</label><input id="cv" type="file"></template></spl-dropzone></div>',
    _spl("spl-textarea", "hiring-manager-message-input", "Qu'est-ce qui vous am\u00e8ne ?", '<textarea id="hiring-manager-message-input"></textarea>'),
    '<spl-button onclick="window.nexts = 1"><template shadowrootmode="open"><button><slot></slot></button></template>Suivant</spl-button>'])


class OnThePage(unittest.TestCase):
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

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()

    writing = 0             # how many more times the app says it is still writing the long box
    newer = None            # the version the app has, when it is newer than the loaded one

    def open(self, html, url=JOB + "/apply/applyManually"):
        """The page with content.js on it; the app's side is ext.reply itself."""
        page = self.browser.new_page()
        self.addCleanup(page.close)
        self.asked, self.updates, self.typed, self.sent = [], [], [], []

        def send(raw):
            m = json.loads(raw)
            if m["type"] in ("version", "reload"):
                self.updates.append(m["type"])
                return {"update": self.newer}
            if m["type"] == "submitted":
                self.sent.append(m["text"])
                return {"applied": True}
            if m["type"] == "typed":
                self.typed.append({f["label"]: f["value"] for f in m["fields"]})
                return {"kept": 1}
            self.asked.append(m)
            if m["type"] == "file":
                return {"name": "cv.pdf", "mime": "application/pdf", "data": "ZG9jeA=="}
            if self.writing and any(f["label"] == "Which tools have you built?" for f in m["fields"]):
                self.writing -= 1
                return {"job": "", "note": "Still writing 1.", "answers": [None], "writing": [0]}
            return {"job": "Research Intern · Org A", "note": "",
                    "answers": [ext.reply(f, ANSWERS, learned={"which tools have you built": "A mesh tool."}, why="I like meshes.", project="", org="Org A") for f in m["fields"]]}
        page.expose_function("pySend", send)
        page.route("**/*", lambda r: r.fulfill(body=f"<!doctype html><body>{html}</body>", content_type="text/html"))
        page.goto(url)
        page.evaluate("window.chrome = {runtime: {sendMessage: m => pySend(JSON.stringify(m))}}")
        page.add_script_tag(content=(ROOT / "extension" / "content.js").read_text(encoding="utf-8").replace("}, 20000);", "}, 500);"))
        return page

    def done(self, page):
        page.wait_for_selector("#jobsearch-panel[data-state=done]", state="attached", timeout=15_000)

    def test_workday_page(self):
        page = self.open(WORKDAY)
        self.done(page)
        self.assertEqual([page.input_value(s) for s in ("#a", "#b", "#o")], ["Alex", "mine@example.org", ""])       # hers stays
        self.assertEqual(page.inner_text("#v"), "Yes")
        self.assertEqual([e.input_value() for e in page.locator("[data-automation-id^=dateSection]").all()], ["05", "15", "2027"])
        self.assertTrue(page.is_checked("#g2"))
        self.assertEqual(page.evaluate("document.querySelector('[data-automation-id=file-upload-input-ref]').files[0].name"), "cv.pdf")
        self.assertIn("orange", page.evaluate("document.querySelector('[data-automation-id=formField-odd]').style.outline"))
        self.assertIsNone(page.evaluate("window.nexts || null"))                                        # never presses Next
        page.evaluate("""() => { document.querySelector('[data-automation-id=formField-first]').remove();
          document.body.insertAdjacentHTML('beforeend', '<div data-automation-id="formField-n"><label for="n">Github</label><input id="n"></div>') }""")
        page.wait_for_function("document.querySelector('#n').value !== ''", timeout=10_000)             # she went to the next page
        self.assertEqual(page.input_value("#n"), ANSWERS["github"])

    def test_lever_page(self):
        page = self.open(LEVER, "https://jobs.lever.co/org-a/123/apply")
        self.done(page)
        self.assertEqual(page.input_value("[name='urls[GitHub]']"), ANSWERS["github"])
        self.assertTrue(page.is_checked("[name=c][value=Yes]"))
        self.assertEqual(page.input_value("select"), "Female")
        self.assertEqual(page.evaluate("document.querySelector('[name=resume]').files.length"), 1)

    def test_personio_page(self):
        with mock.patch.dict(ANSWERS, last_name="Example", availability="May 15, 2027"):
            page = self.open(PERSONIO, "https://org-a.jobs.personio.com/job/1234567/apply")
            self.done(page)
        self.assertEqual([page.input_value(s) for s in ("#field-first_name", "#field-last_name", "#field-available_from", "#o")],
                         ["Alex", "Example", "May 15, 2027", ""])
        self.assertEqual([page.evaluate(f"document.querySelector('#{i}').files.length") for i in ("cv", "letter", "other")], [1, 1, 0])
        self.assertEqual([a["which"] for a in self.asked if a["type"] == "file"], ["cv", "letter"])
        self.assertEqual(page.evaluate("document.querySelector('#odd').style.outline"), "")          # empty, but not required
        self.assertEqual(page.evaluate("[document.querySelector('fieldset').style.outline, window.sent || 0]"), ["", 0])

    def test_smartrecruiters_page(self):
        with mock.patch.dict(ANSWERS, last_name="Example", phone="+1 (000) 555-0100", city="Springfield", location="Springfield, RI, United States"):
            page = self.open(SMART, f"https://jobs.smartrecruiters.com/oneclick-ui/company/OrgA/publication/{SMART_CODE}")
            self.done(page)
        # Playwright looks into shadow roots by itself.
        self.assertEqual([page.input_value(s) for s in ("input#first-name-input", "input#last-name-input", "input#email-input", "input#confirm-email-input",
                                                        "input#c", "input#t", "input#facebook-input", "textarea")],
                         ["Alex", "Example", "alex@example.org", "alex@example.org", "Springfield, RI, United States", "+1 (000) 555-0100", "", "I like meshes."])
        self.assertEqual([page.locator(s).evaluate("e => e.files.length") for s in ("#auto", "#cv")], [0, 1])
        orange = page.locator("spl-input, spl-textarea, spl-dropzone").evaluate_all("all => all.filter(e => e.style.outline).map(e => e.id)")
        self.assertEqual(orange, ["t"])          # the phone: she checks the country next to it (Facebook is not required)
        self.assertIsNone(page.evaluate("window.nexts || null"))

    def test_smartrecruiters_form_knows_its_posting(self):
        link = "https://jobs.smartrecruiters.com/oneclick-ui/company/OrgA/publication/" + SMART_CODE
        page = self.open(f'<a href="{link}">Apply</a>', "https://jobs.smartrecruiters.com/orga/7440001-research-intern")
        self.assertEqual(page.evaluate(f"localStorage.getItem('jobsearch-{SMART_CODE}')"), "7440001")
        page = self.open(f'<a href="{link}">A</a><a href="{link[:-1]}2">B</a>', "https://jobs.smartrecruiters.com/orga/7440002")
        self.assertEqual(page.evaluate("localStorage.length"), 0)               # two forms: which one is unknown

    def test_smartrecruiters_address_for_the_app(self):
        page = self.browser.new_page()
        self.addCleanup(page.close)
        page.evaluate("""() => { window.urls = []; window.fetch = async (a, o) => { urls.push(JSON.parse(o.body).url); return {ok: true, json: async () => ({})} };
          window.chrome = {runtime: {onMessage: {addListener: f => { window.hear = f }}}} }""")
        page.add_script_tag(content=(ROOT / "extension" / "background.js").read_text(encoding="utf-8"))
        form = f"https://jobs.smartrecruiters.com/oneclick-ui/company/OrgA/publication/{SMART_CODE}"
        urls = page.evaluate("""async form => { for (const [url, posting] of [[form, "7440001"], [form, ""], [form, "../x"], ["https://jobs.lever.co/a/1/apply", "7440001"]])
          await new Promise(r => hear({type: "answers", posting}, {url}, r)); return urls }""", form)
        self.assertEqual(urls, ["https://jobs.smartrecruiters.com/OrgA/7440001/apply", form, form, "https://jobs.lever.co/a/1/apply"])
        # From the list to a job without a new page: Chrome still says the list. Another site is never believed.
        board, now = "https://jobs.ashbyhq.com/org-a", "https://jobs.ashbyhq.com/org-a/11111111-2222-3333-4444-555555555555"
        self.assertEqual(page.evaluate("""async ([board, now]) => { urls.length = 0;
          for (const at of [now, "https://evil.example/x"]) await new Promise(r => hear({type: "apply", at}, {url: board}, r)); return urls }""", [board, now]), [now, board])
        job = "https://jobs.smartrecruiters.com/orga/7440001"
        self.assertEqual([ext.same_job(job, u) for u in urls], [True, False, False, False])

    def test_a_newer_version_reloads_itself_once(self):
        self.newer = "9.9"
        page = self.open(WORKDAY)
        page.wait_for_timeout(1000)
        self.assertEqual(self.updates, ["version", "reload"])
        self.assertEqual((self.asked, page.input_value("#a")), ([], ""))       # nothing is filled in by the old one
        page.wait_for_function("!window.chrome?.runtime?.sendMessage", timeout=8000)      # the page opened again
        page.evaluate("window.chrome = {runtime: {sendMessage: m => pySend(JSON.stringify(m))}}")
        page.add_script_tag(content=(ROOT / "extension" / "content.js").read_text(encoding="utf-8"))
        self.done(page)                                                        # still the old one: work with it, no loop
        self.assertEqual(self.updates, ["version", "reload", "version"])

    def test_the_apps_own_pages_load_a_newer_version(self):
        for newer, want in (("9.9", ["version", "reload", "version"]), (None, ["version", "version"])):
            page, asked = self.browser.new_page(), []
            self.addCleanup(page.close)
            page.expose_function("pySend", lambda m: asked.append(m["type"]) or {"update": newer})
            page.route("**/*", lambda r: r.fulfill(body="<!doctype html><body>Today</body>", content_type="text/html"))
            page.goto("http://127.0.0.1:8001/today")
            page.evaluate("window.chrome = {runtime: {sendMessage: m => pySend(m)}}")
            page.add_script_tag(content=(ROOT / "extension" / "update.js").read_text(encoding="utf-8"))
            page.wait_for_timeout(500)
            page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")      # she comes back to the tab
            page.wait_for_timeout(500)
            self.assertEqual(asked, want)                                               # each version only once

    def test_stays_out_of_sign_in_and_other_pages(self):
        for html, url in ((WORKDAY + '<input type="password">', JOB + "/apply"), (WORKDAY, JOB)):
            page = self.open(html, url)
            page.wait_for_timeout(2500)
            self.assertEqual((page.input_value("#a"), self.asked), ("", []))

    NEXT = """<div data-automation-id="formField-a"><label for="a">First Name*</label><input id="a"></div>
      <div data-automation-id="formField-m"><label for="m">Middle Name</label><input id="m"></div>%s
      <button type="button" onclick="window.nexts=(window.nexts||0)+1">%s</button>"""

    def pressed(self, extra="", button="Save and Continue", touch=False):
        page = self.open(self.NEXT % (extra, button))
        self.done(page)
        if touch:
            page.mouse.click(5, 5)
        page.wait_for_timeout(9000)
        return page.evaluate("window.nexts || 0")

    def test_presses_next_once_when_nothing_required_is_left(self):
        self.assertEqual(self.pressed(), 1)                    # an empty optional box doesn't hold it up

    def test_next_waits_for_her(self):
        odd = '<div data-automation-id="formField-o"><label for="o">Favourite colour%s</label><input id="o"%s></div>'
        self.assertEqual(self.pressed(odd % ("*", "")), 0)
        self.assertEqual(self.pressed(odd % ("", " aria-required=true")), 0)
        self.assertEqual(self.pressed(touch=True), 0)          # she is looking at something

    def test_never_presses_submit(self):
        for button in ("Submit", "Submit application", "Next: submit"):
            self.assertEqual(self.pressed(button=button), 0, button)
        self.assertEqual(self.pressed("<button type=button>Submit</button>"), 0)     # a last page

    def test_picks_her_country_code_in_a_search_box(self):
        box = """<div data-automation-id="formField-pc"><label for="pc">Country Phone Code*</label>
          <div data-automation-id="multiSelectContainer"><span id="chosen"></span><input id="pc" data-automation-id="searchBox"></div></div>
          <script>pc.addEventListener("keydown", e => { if (e.key !== "Enter") return; const l = document.createElement("div");
            for (const t of %s) { const o = document.createElement("div"); o.setAttribute("role", "option"); o.textContent = t;
              o.onclick = () => { chosen.innerHTML = '<b data-automation-id="selectedItem">' + t + '</b>'; pc.value = ""; l.remove(); }; l.append(o); }
            if (pc.value) document.body.append(l); });</script>"""
        with mock.patch.dict(ANSWERS, phone_code="+1", country="United States"):
            page = self.open(box % '["Canada (+1)", "United States of America (+1)"]')
            self.done(page)
            self.assertEqual((page.inner_text("#chosen"), page.locator("[style*=orange]").count()), ("United States of America (+1)", 0))
            page = self.open(box % '["Canada (+1)"]')
            self.done(page)
            self.assertEqual((page.inner_text("#chosen"), page.input_value("#pc"), page.locator("[style*=orange]").count()), ("", "", 1))

    def test_how_did_you_hear_goes_down_the_levels_of_a_menu(self):
        with mock.patch.dict(ANSWERS, heard="Through alumni"):
            page = self.open("""<div data-automation-id="formField-s"><label for="s">How Did You Hear About Us?*</label>
              <div data-automation-id="multiSelectContainer"><span id="chosen"></span><input id="s" data-automation-id="searchBox"></div></div>
              <div id="list"></div><script>const show = (names, then) => { list.innerHTML = ""; for (const t of names) { const o = document.createElement("div");
                o.setAttribute("role", "option"); o.textContent = t; o.onclick = () => then(t); list.append(o); } };
              s.onclick = () => show(["Employee Referral", "Company Website"], t => show(["Org A Careers", "Agency"], t2 => {
                chosen.innerHTML = '<b data-automation-id="selectedItem">' + t + " > " + t2 + "</b>"; list.innerHTML = ""; }));</script>""")
            self.done(page)
            self.assertEqual((page.inner_text("#chosen"), page.locator("[style*=orange]").count()), ("Company Website > Org A Careers", 0))

    def test_a_date_with_only_a_year(self):
        with mock.patch.dict(ANSWERS, graduation="May 2030"):
            page = self.open("""<div data-automation-id="formField-g"><label for="g">Expected graduation date*</label>
              <input id="g" data-automation-id="dateSectionYear-input"></div>""")
            self.done(page)
            self.assertEqual(page.input_value("#g"), "2030")

    def test_a_type_to_search_box_is_left_to_her(self):
        """Typed text there chooses nothing, so it must not count as filled in."""
        page = self.open("""<div data-automation-id="formField-h"><label for="h">Github*</label><div data-automation-id="multiSelectContainer">
          <input id="h" data-automation-id="searchBox"></div></div><div data-automation-id="formField-c"><label for="c">First name*</label>
          <input id="c" role="combobox"></div>""")
        self.done(page)
        self.assertEqual((page.input_value("#h"), page.input_value("#c")), ("", ""))
        self.assertEqual(page.locator("[style*=orange]").count(), 2)

    def test_comes_back_to_a_box_the_app_is_still_writing(self):
        self.writing = 2
        page = self.open('<div data-automation-id="formField-t"><label for="t">Which tools have you built?</label><textarea id="t"></textarea></div>')
        page.wait_for_function("document.querySelector('#t').value === 'A mesh tool.'", timeout=15_000)
        self.done(page)
        self.assertEqual(page.locator("[style*=orange]").count(), 0)
        self.assertEqual(len(self.asked), 3)                               # the third time it got its answer

    def test_sends_what_she_typed_or_changed_when_the_page_is_finished(self):
        page = self.open("""<div data-automation-id="formField-a"><label for="a">First Name</label><input id="a"></div>
          <div data-automation-id="formField-g"><label for="g">Github</label><input id="g"></div>
          <div data-automation-id="formField-d"><label for="d">Do you drive?</label><input id="d"></div><button type="button" id="s">Submit</button><button type="button" id="x">Help</button>""")
        self.done(page)
        page.fill("#a", "Sam")
        page.fill("#d", "Yes")
        page.click("#x")
        self.assertEqual(self.typed, [])
        page.click("#s")
        page.click("#s")
        page.wait_for_timeout(300)
        self.assertEqual(self.typed, [{"First Name": "Sam", "Do you drive?": "Yes"}])        # once, and not what the app filled in

    def test_tells_the_app_when_the_site_confirms_her_submit(self):
        page = self.open("""<div id="f"><div data-automation-id="formField-a"><label for="a">First Name</label><input id="a"></div>
          <input type="file"><button type="button" id="s">Submit application</button></div>""")
        self.done(page)
        page.evaluate("document.body.insertAdjacentHTML('beforeend', '<p>Thank you for applying soon.</p>')")
        page.click("#s")
        page.wait_for_timeout(1500)
        self.assertEqual(self.sent, [])                        # the form is still there
        page.evaluate("document.querySelector('#f').remove()")
        page.wait_for_timeout(1500)
        self.assertEqual(len(self.sent), 1)

    def test_what_she_changes_is_left_alone(self):
        page = self.open(WORKDAY)
        self.done(page)
        page.fill("#a", "")
        page.wait_for_timeout(2500)
        self.assertEqual(page.input_value("#a"), "")


class ApplyButton(unittest.TestCase):
    setUpClass, tearDownClass = classmethod(OnThePage.setUpClass.__func__), classmethod(OnThePage.tearDownClass.__func__)

    def test_shows_on_a_posting_and_starts_only_on_her_click(self):
        page = self.browser.new_page()
        self.addCleanup(page.close)
        asked = []

        def send(raw):
            asked.append(json.loads(raw)["type"])
            return {"state": "working", "text": "Writing"} if asked[-1] == "apply" else {"state": "new", "text": "", "button": "Apply"}
        page.expose_function("pySend", send)
        page.route("**/*", lambda r: r.fulfill(body="<!doctype html><body>Job</body>", content_type="text/html"))

        def go(url):
            asked.clear()
            page.goto(url)
            page.evaluate("window.chrome = {runtime: {sendMessage: m => pySend(JSON.stringify(m))}}")
            page.add_script_tag(content=(ROOT / "extension" / "apply.js").read_text(encoding="utf-8"))
            page.wait_for_timeout(500)
        job = "jobs.lever.co/org-a/11111111-2222-3333-4444-555555555555"
        for url in ("https://jobs.lever.co/org-a", f"https://{job}/apply"):         # no single job; the form itself
            go(url)
            self.assertEqual((asked, page.locator("#jobsearch-apply").count()), ([], 0), url)
        go("https://org-a.jobs.personio.de/job/1234567")
        self.assertEqual(asked, ["job"])
        go("https://www.ycombinator.com/companies/org-a")
        self.assertEqual(asked, [])
        go("https://www.ycombinator.com/companies/org-a/jobs/47AbCdE-vision-intern")
        self.assertEqual(asked, ["job"])
        go(f"https://{job}")
        self.assertEqual(asked, ["job"])
        box = page.locator("#jobsearch-apply").bounding_box()
        page.mouse.click(box["x"] + 40, box["y"] + 25)
        page.wait_for_selector("#jobsearch-apply[data-state=working]", state="attached", timeout=5000)
        self.assertEqual(asked[:2], ["job", "apply"])

    def panel(self, url, body, answer):
        """The button on this posting; answer(type) is what the app says. Shadow root open, so the test can press in it."""
        page = self.browser.new_page()
        self.addCleanup(page.close)
        asked = []
        page.expose_function("pySend", lambda raw: asked.append(json.loads(raw)["type"]) or answer(asked[-1]))
        page.route("**/*", lambda r: r.fulfill(body=f"<!doctype html><body>{body}</body>", content_type="text/html"))
        page.goto(url)
        page.evaluate("window.chrome = {runtime: {sendMessage: m => pySend(JSON.stringify(m))}}")
        page.add_script_tag(content=(ROOT / "extension" / "apply.js").read_text(encoding="utf-8").replace('"closed"', '"open"'))
        return page, asked

    def test_apply_goes_on_to_the_form_when_the_letter_is_ready(self):
        ready = {"state": "ready", "text": "Ready", "button": "Open the form", "form": True, "no": True}
        uid = "11111111-2222-3333-4444-555555555555"
        smart = f"https://jobs.smartrecruiters.com/oneclick-ui/company/OrgA/publication/{uid}"
        for url, body, form in ((f"https://jobs.lever.co/org-a/{uid}", "Job", f"https://jobs.lever.co/org-a/{uid}/apply"),
                                ("https://org-a.jobs.personio.de/job/1234567", "Job", "https://org-a.jobs.personio.de/job/1234567/apply"),
                                (JOB, "Job", JOB + "/apply/applyManually"),
                                ("https://jobs.smartrecruiters.com/orga/7440001-intern", f'<a href="{smart}">Bewerben</a>', smart),
                                ("https://www.amazon.jobs/en/jobs/123/intern", '<a href="https://evil.example/x">Apply now</a><a href="https://account.amazon.jobs/jobs/123/apply">Apply now</a>',
                                 "https://account.amazon.jobs/jobs/123/apply"),
                                ("https://atoz.amazon/en-us/jobs/job/123", "<button onclick=\"location.href='https://atoz.amazon.work/en-us/jobs-new/applications/123/apply'\">Apply now</button>",
                                 "https://atoz.amazon.work/en-us/jobs-new/applications/123/apply")):
            page, asked = self.panel(url, body, lambda t: ready if t == "apply" else {"state": "new", "text": "", "button": "Apply", "no": True})
            page.click("#jobsearch-apply button >> nth=0")
            page.wait_for_url(form, timeout=5000)
            self.assertEqual(asked[:2], ["job", "apply"], url)
        page, _ = self.panel("https://jobs.ashbyhq.com/org-a", "Jobs", lambda t: {"state": "new", "button": "Apply", "no": True})
        page.evaluate("window.sent = []; const f = chrome.runtime.sendMessage; chrome.runtime.sendMessage = m => { sent.push(m.at); return f(m) }; 0")
        page.evaluate(f"history.pushState(null, '', '/org-a/{uid}')")                               # the list becomes a job
        page.wait_for_selector("#jobsearch-apply", state="attached", timeout=5000)
        self.assertEqual(page.evaluate("sent[0]"), f"https://jobs.ashbyhq.com/org-a/{uid}")
        page, asked = self.panel(f"https://jobs.lever.co/org-a/{uid}", "Job", lambda t: ready)       # ready before: nothing opens by itself
        page.wait_for_timeout(700)
        self.assertEqual((page.url, asked), (f"https://jobs.lever.co/org-a/{uid}", ["job"]))

    def test_not_interested(self):
        page, asked = self.panel("https://jobs.lever.co/org-a/11111111-2222-3333-4444-555555555555", "Job", lambda t:
                                 {"state": "skipped", "text": "Not interested", "button": "Apply after all"} if t == "skip" else {"state": "new", "button": "Apply", "no": True})
        page.click("text=Not interested")
        page.wait_for_selector("#jobsearch-apply[data-state=skipped]", state="attached", timeout=5000)
        self.assertEqual(asked, ["job", "skip"])
        self.assertFalse(page.locator("#jobsearch-apply button >> nth=1").is_visible())


class Manifest(unittest.TestCase):
    # Chrome only takes a change to these files when "version" goes up: after a change, raise it and copy the new pair here.
    RELEASED = ("2.7", "6de790cb8602")

    def test_every_change_has_a_new_version(self):
        import hashlib
        m = json.loads((ROOT / "extension" / "manifest.json").read_text(encoding="utf-8"))
        code = b"".join((ROOT / "extension" / f).read_bytes() for f in ("background.js", "content.js", "apply.js", "update.js"))
        self.assertEqual((m["version"], hashlib.sha256(code).hexdigest()[:12]), self.RELEASED)

    def test_the_id_matches_the_app_and_it_reaches_only_this_computer(self):
        import base64
        import hashlib
        m = json.loads((ROOT / "extension" / "manifest.json").read_text(encoding="utf-8"))
        digest = hashlib.sha256(base64.b64decode(m["key"])).hexdigest()[:32]
        self.assertEqual(ext.ORIGIN, "chrome-extension://" + "".join(chr(97 + int(c, 16)) for c in digest))
        self.assertEqual(m["host_permissions"], ["http://127.0.0.1:8001/*"])
        self.assertNotIn("permissions", m)


if __name__ == "__main__":
    unittest.main()
