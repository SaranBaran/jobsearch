"""Noticing that the owner pressed Submit, in a real headless Chrome with made-up pages. Nothing here submits."""
import unittest
from pathlib import Path
from unittest import mock

from jobsearch.agents import formfill

FORM = """<form><label>Name <input id=n name=name></label><input type=file></form>
<p>Thank you for applying to Example. Your application has been received is what you'll see at the end.</p>
<script>setTimeout(() => { %s }, %d)</script>"""
DONE = "document.body.innerHTML = '<h1>Thank you for applying</h1><p>Your application has been received.</p>'"
SPAM = "document.querySelector('p').innerText = 'Your application was flagged as possible spam.'"


class Submitted(unittest.TestCase):
    def test_only_the_thank_you_page_counts(self):
        try:
            from playwright.sync_api import sync_playwright
            with sync_playwright() as p:
                b = p.chromium.launch(channel="chrome", headless=True)
                page = b.new_page()
                for html, want in ((FORM % ("", 0), False), (FORM % (SPAM, 0), False), (FORM % (DONE, 0), True),
                                   ("<h1>Example</h1><p>Page not found</p>", False)):
                    page.set_content(html)
                    page.wait_for_timeout(100)
                    self.assertEqual(formfill.submitted(page), want, html[-60:])
                b.close()
        except ImportError:
            self.skipTest("no playwright")

    def test_next_form_opens_after_a_submit(self):
        """Two jobs: the first one's page turns into the thank-you page, then the second opens."""
        got = {1: [], 2: []}
        pages = {f"https://jobs.ashbyhq.com/x/{n}/application": FORM % (DONE if n == 1 else "window.close()", 1500) for n in got}
        job = lambda n: {"url": f"https://jobs.ashbyhq.com/x/{n}", "files": {}, "why": "", "report": got[n].append}
        queue = [job(2)]
        from playwright.sync_api import BrowserType, BrowserContext
        launch, new_page = BrowserType.launch, BrowserContext.new_page

        def fake_page(ctx):
            page = new_page(ctx)
            page.route("**/*", lambda r: r.fulfill(body=pages.get(r.request.url, ""), content_type="text/html"))
            return page

        def fill(page, *a):
            if "x/2" in page.url:
                page.close()                       # the owner closes the last tab: the window is done
            return {"filled": [], "left": [], "why": []}
        with mock.patch.object(BrowserType, "launch", lambda s, **k: launch(s, channel="chrome", headless=True)), \
                mock.patch.object(BrowserContext, "new_page", fake_page), mock.patch.object(formfill, "fill", fill), \
                mock.patch.object(formfill, "KEEP_SECONDS", 1):
            formfill.open_and_fill([job(1)], {}, lambda: queue.pop() if queue else None)
        self.assertEqual(got[1], [{"filled": [], "left": [], "why": []}, {"submitted": True, "typed": {}}])
        self.assertEqual(len(got[2]), 1)

    def test_what_she_typed_is_kept_when_she_closes_the_form_without_submitting(self):
        got = []
        from playwright.sync_api import BrowserType, BrowserContext
        launch, new_page = BrowserType.launch, BrowserContext.new_page
        html = "<form><div data-js-box=0 data-js-was='' data-js-kind=text data-js-label='Do you drive?'><input data-js-field=0 value=Yes></div><input type=file></form>"

        def fake_page(ctx):
            page = new_page(ctx)
            page.route("**/*", lambda r: r.fulfill(body=html, content_type="text/html"))
            return page
        read, seen = formfill.typed, []

        def typed(page, *a):
            seen.append(read(page, *a))
            if len(seen) == 2:
                page.close()                       # she closes the tab
            return seen[-1]
        with mock.patch.object(BrowserType, "launch", lambda s, **k: launch(s, channel="chrome", headless=True)), \
                mock.patch.object(formfill, "typed", typed), \
                mock.patch.object(BrowserContext, "new_page", fake_page), mock.patch.object(formfill, "fill", lambda page, *a: {"filled": []}):
            formfill.open_and_fill([{"url": "https://jobs.ashbyhq.com/x/1", "files": {}, "why": "", "report": got.append}], {})
        self.assertEqual(got, [{"filled": []}, {"typed": {"do you drive": "Yes"}}])


if __name__ == "__main__":
    unittest.main()
