"""Today shows one thing at a time (real Chrome, pages served from the test app), and the People tabs. No network."""
import unittest

from jobsearch import tracker
from jobsearch.agents import linkedin_flow as lf, people
from tests.test_people_score import CFG
from tests.test_people_today import DAY1
from tests.test_web_c2 import C2Base

SITE = "http://localhost"          # copying needs a page Chrome trusts


class Base(C2Base):
    def connect(self, name, org=None):
        org_id = tracker.get_or_create_org(self.conn, org, hires_international="yes") if org else None
        pid = tracker.upsert_person(self.conn, name, org_id, relationship="LinkedIn", in_tracker=1)
        lf.mark_accepted(self.conn, pid, DAY1)
        people.write_connection_messages(self.conn, CFG, DAY1, self.kw)
        return pid


class Today(Base):
    def setUp(self):
        super().setUp()
        from playwright.sync_api import sync_playwright
        self.ana, self.ben = self.connect("Ana New"), self.connect("Ben New", "Org <N>")
        self.site = self.made()
        self.play = sync_playwright().start()
        self.browser = self.play.chromium.launch(channel="chrome", headless=True)
        self.page = self.browser.new_page(permissions=["clipboard-read", "clipboard-write"])
        self.errors = []
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        self.page.route("**/*", self.serve)
        self.page.goto(f"{SITE}/today")

    def tearDown(self):
        self.browser.close()
        self.play.stop()
        super().tearDown()

    def serve(self, route):
        r = route.request
        got = self.site.request(r.method, r.url.replace(SITE, "", 1).split("#")[0], content=r.post_data_buffer,
                                headers={k: v for k, v in r.headers.items() if k == "content-type"})
        if got.status_code == 303:          # Chrome can't be handed a redirect here: a page that goes there does the same
            return route.fulfill(content_type="text/html", body=f"<script>location.replace({got.headers['location']!r})</script>")
        route.fulfill(status=got.status_code, body=got.content, content_type=got.headers.get("content-type", ""))

    def shown(self):
        return [c.get_attribute("id") for c in self.page.query_selector_all("section .pick") if c.is_visible()]

    def test_one_card_then_the_next_then_the_next_step(self):
        self.assertEqual(self.shown(), [f"conn-{self.ana}"])          # no replies: starts at the first step with something
        self.assertIn("Ben New", self.page.inner_text("#next"))
        self.assertIn("Org <N>", self.page.inner_text("#next"))        # a name is text, never markup
        self.page.click(f"#conn-{self.ana} >> text=I sent it on LinkedIn")
        self.page.wait_for_selector(f"#conn-{self.ben}")
        self.assertEqual(self.shown(), [f"conn-{self.ben}"])
        self.assertEqual(self.page.locator(".daybar i.done").count(), 1)
        self.page.click(f"#conn-{self.ben} >> text=I sent it on LinkedIn")
        self.page.wait_for_selector("section .pick[id^=pick-]")
        self.assertEqual(len(self.shown()), 1)                          # Message connections is done: on to Reach out
        self.assertEqual(self.errors, [])

    def test_copy_hands_over_to_i_sent_it(self):
        card = self.page.locator(f"#conn-{self.ana}")
        self.assertFalse(card.locator("[data-hint]").is_visible())
        card.locator("text=Copy message").click()
        card.locator("[data-hint]").wait_for(state="visible")
        self.assertIn("Hello Ana,", self.page.evaluate("navigator.clipboard.readText()"))
        self.assertEqual(card.locator(".go").inner_text(), "✓ I sent it on LinkedIn")

    def test_pick_from_the_list_and_show_everything(self):
        self.page.click("#next >> text=Ben New")
        self.assertEqual(self.shown(), [f"conn-{self.ben}"])
        self.page.click(".daybar >> text=Reach out")
        self.assertEqual(len(self.shown()), 1)
        self.page.click("#whole")
        self.assertGreater(len(self.shown()), 3)
        self.page.reload()
        self.assertGreater(len(self.shown()), 3)                        # remembered
        self.page.click("#whole")
        self.assertEqual(len(self.shown()), 1)


class PeopleTabs(Base):
    def test_a_find_a_recruiter_task_can_be_closed(self):
        c = self.client()
        pick = self.conn.execute("INSERT INTO daily_picks (date, slot, kind, reason) VALUES (?, 6, 'find_recruiter', "
                                 "'find a recruiter at Org Q, then: people add-recruiter')", (DAY1.isoformat(),)).lastrowid
        self.conn.commit()
        page = c.get("/today").text
        self.assertIn('<h3 class="title">Find a recruiter at Org Q</h3>', page)
        self.assertIn("1 thing left today", page)
        c.post(f"/today/{pick}/not-now")
        self.assertNotIn("left today", c.get("/today").text)

    def test_everyone_is_on_one_tab(self):
        ana = self.connect("Ana New")
        tracker.upsert_person(self.conn, "Sam Sent", None, in_tracker=1, status="sent")
        tracker.upsert_person(self.conn, "Rae Replied", None, in_tracker=1, status="replied")
        lf.mark_requested(self.conn, tracker.upsert_person(self.conn, "Wes Waiting", None, in_tracker=1), DAY1)
        tracker.upsert_person(self.conn, "Nia Nobody", None, in_tracker=1)
        self.conn.commit()
        c, names = self.client(), {"new": "Ana New", "waiting": "Wes Waiting", "messaged": "Sam Sent", "replied": "Rae Replied", "rest": "Nia Nobody"}
        for show, name in names.items():
            page = c.get(f"/people?show={show}").text
            self.assertEqual([n for n in names.values() if n in page], [name], show)
        self.assertTrue(all(n in c.get("/people").text for n in names.values()))
        self.assertIn("Hello Ana,", c.get("/people?show=new").text)     # the message is beside the list
        r = c.post(f"/people/{ana}/messaged", data={"back": "/people?show=new"})
        self.assertEqual(r.headers["location"], "/people?show=new")
        self.assertEqual(self.events(ana), 1)

    def test_font_comes_from_the_app(self):
        c = self.client()
        self.assertEqual(c.get("/static/atkinson-latin.woff2").status_code, 200)
        self.assertNotIn("googleapis", c.get("/people").text)


del C2Base, Base      # base classes: don't run their tests here
