"""UI part 1, task 1: shared nav, / -> /today, tracker at /status, renamed applied button, next links."""
import unittest

from jobsearch import tracker
from tests.test_web_c import WebBase


class NavAndRedirects(WebBase):
    def test_root_redirects_to_today(self):
        r = self.client().get("/")
        self.assertEqual(r.status_code, 303)
        self.assertEqual(r.headers["location"], "/today")

    def test_every_page_has_nav(self):
        c = self.client()
        for path in ("/today", "/status", "/scout"):
            body = c.get(path).text
            for href in ("/today", "/status", "/scout"):
                self.assertIn(f'href="{href}"', body, (path, href))

    def test_applied_button_renamed(self):
        body = self.client().get("/scout").text
        self.assertIn("✓ I applied on their site", body)
        self.assertIn("The app doesn't apply for you here.", body)
        self.assertNotIn(">I applied<", body)

    def test_message_carries_next_link(self):
        body = self.client().get("/today?msg=x&next=/scout&nextlabel=Open%20jobs").text
        self.assertIn("x", body)
        self.assertIn('<a href="/scout">Open jobs</a>', body)

    def test_status_shows_waiting_lists(self):
        pid = tracker.upsert_person(self.conn, "Waiting Wendy", self.org_a)
        self.conn.execute("UPDATE people SET li_request_at = ? WHERE id = ?", ("2026-12-20", pid))
        self.conn.commit()
        body = self.client().get("/status").text
        self.assertIn("Waiting for LinkedIn acceptance", body)
        self.assertIn("Waiting Wendy", body)


if __name__ == "__main__":
    unittest.main()
