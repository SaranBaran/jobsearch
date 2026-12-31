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

    def test_files(self):
        for label, want in (("Resume/CV", {"file": "cv"}), ("Cover Letter", {"file": "letter"}), ("Transcript", None)):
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

    def test_an_unknown_job_gets_only_the_saved_answers(self):
        other = JOB.replace("R123", "R1234") + "/apply"
        r = self.post(url=other).json()
        self.assertEqual((r["answers"], r["job"]), ([{"text": "Alex"}, None], ""))
        self.assertEqual(self.post("file", url=other, which="cv").status_code, 404)

    def test_no_ai_means_nothing_is_filled_in(self):
        rule = "Please do not use AI to write your application."
        self.assertEqual(self.post(text=rule).json()["answers"], [None, None])
        self.conn.execute("UPDATE opportunities SET posting_text = ? WHERE id = ?", (rule, self.opp))
        self.conn.commit()
        r = self.post().json()
        self.assertEqual(r["answers"], [None, None])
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

    def open(self, html, url=JOB + "/apply/applyManually"):
        """The page with content.js on it; the app's side is ext.reply itself."""
        page = self.browser.new_page()
        self.addCleanup(page.close)
        self.asked = []

        def send(raw):
            m = json.loads(raw)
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

    def test_stays_out_of_sign_in_and_other_pages(self):
        for html, url in ((WORKDAY + '<input type="password">', JOB + "/apply"), (WORKDAY, JOB)):
            page = self.open(html, url)
            page.wait_for_timeout(2500)
            self.assertEqual((page.input_value("#a"), self.asked), ("", []))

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
