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
<div data-automation-id="formField-odd"><label for="o">Mother's maiden name</label><input id="o"></div>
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

    newer = None            # the version the app has, when it is newer than the loaded one

    def open(self, html, url=JOB + "/apply/applyManually"):
        """The page with content.js on it; the app's side is ext.reply itself."""
        page = self.browser.new_page()
        self.addCleanup(page.close)
        self.asked, self.updates = [], []

        def send(raw):
            m = json.loads(raw)
            if m["type"] in ("version", "reload"):
                self.updates.append(m["type"])
                return {"update": self.newer}
            self.asked.append(m)
            if m["type"] == "file":
                return {"name": "cv.pdf", "mime": "application/pdf", "data": "ZG9jeA=="}
            return {"job": "Research Intern · Org A", "note": "",
                    "answers": [ext.reply(f, ANSWERS, learned={}, why="I like meshes.", project="", org="Org A") for f in m["fields"]]}
        page.expose_function("pySend", send)
        page.route("**/*", lambda r: r.fulfill(body=f"<!doctype html><body>{html}</body>", content_type="text/html"))
        page.goto(url)
        page.evaluate("window.chrome = {runtime: {sendMessage: m => pySend(JSON.stringify(m))}}")
        page.add_script_tag(content=(ROOT / "extension" / "content.js").read_text(encoding="utf-8"))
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
        page = self.open("""<div data-automation-id="formField-h"><label for="h">Github</label><div data-automation-id="multiSelectContainer">
          <input id="h" data-automation-id="searchBox"></div></div><div data-automation-id="formField-c"><label for="c">First name</label>
          <input id="c" role="combobox"></div>""")
        self.done(page)
        self.assertEqual((page.input_value("#h"), page.input_value("#c")), ("", ""))
        self.assertEqual(page.locator("[style*=orange]").count(), 2)

    def test_what_she_changes_is_left_alone(self):
        page = self.open(WORKDAY)
        self.done(page)
        page.fill("#a", "")
        page.wait_for_timeout(2500)
        self.assertEqual(page.input_value("#a"), "")


class Manifest(unittest.TestCase):
    # Chrome only takes a change to these files when "version" goes up: after a change, raise it and copy the new pair here.
    RELEASED = ("1.7", "72bd72d40bf1")

    def test_every_change_has_a_new_version(self):
        import hashlib
        m = json.loads((ROOT / "extension" / "manifest.json").read_text(encoding="utf-8"))
        code = b"".join((ROOT / "extension" / f).read_bytes() for f in ("background.js", "content.js"))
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
