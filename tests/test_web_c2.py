"""C2 Today page: recipient line, Look for email, LinkedIn request / accepted / messaged, sections, old Sent gone.
Fakes only: no network, no IMAP, no SMTP."""
import json
from datetime import timedelta
from pathlib import Path

from jobsearch import tracker
from jobsearch.agents import linkedin_flow, people
from tests.test_people_today import DAY1
from tests.test_web_c import WebBase

TEAM = """<html><body><h3>Rob Recruiter</h3><p>Recruiter</p><a href="mailto:rob@example.org">email</a></body></html>"""


class FakeFetcher:
    def __init__(self, pages=None):
        self.pages, self.calls = pages or {}, []

    def get_text(self, url):
        self.calls.append(url)
        if url not in self.pages:
            raise OSError("down")
        return self.pages[url]


class C2Base(WebBase):
    def setUp(self):
        super().setUp()
        # Rita (email) is dismissed so Rob (LinkedIn only) is today's recruiter pick.
        self.conn.execute("UPDATE people SET pool='dismissed' WHERE id=?", (self.ids["Rita"],))
        self.conn.commit()

    def client(self, day=DAY1, accept=None, fetcher=None, **more):
        from fastapi.testclient import TestClient
        from jobsearch.web.app import create_app
        from tests.test_mailer import FakeSMTP
        from tests.test_people_score import CFG
        send_kw = {"smtp_factory": lambda: FakeSMTP(), "password_fn": lambda a: "pw", "sender": "me@example.org",
                   "signature": "Sig", "signature_html": "", "reply_to": [], "bcc": ""}
        app = create_app(self.db_path, draft_kw=self.kw, people_cfg=CFG, today=lambda: day, send_kw=send_kw,
                         reply_check=self.reply, accept_check=accept or (lambda conn, today: []),
                         fetcher=fetcher, allowed_hosts=("testserver",),
                         rundown_pick=lambda conn, d: [], reply_scan=lambda wanted: set(), **more)
        return TestClient(app, follow_redirects=False)

    def pick_of(self, name):
        pid = self.ids[name]
        return self.conn.execute("SELECT * FROM daily_picks WHERE person_id=? ORDER BY id DESC", (pid,)).fetchone()

    def events(self, pid, etype="sent"):
        return self.conn.execute("SELECT COUNT(*) FROM events WHERE person_id=? AND type=?", (pid, etype)).fetchone()[0]

    def made(self, **kw):
        c = self.client(**kw)
        c.post("/today/make")
        return c


class Recipient(C2Base):
    def test_recipient_line_both_cases(self):
        c = self.made()
        page = c.get("/today").text
        self.assertIn("Email to ada@example.org", page)
        self.assertIn("No email: LinkedIn", page)


class OldSentGone(C2Base):
    def test_sent_route_logs_nothing_and_no_button(self):
        c = self.made()
        pick = self.pick_of("Ada A1")
        r = c.post(f"/today/{pick['id']}/sent")
        self.assertIn(r.status_code, (303, 404))
        self.assertEqual(self.events(self.ids["Ada A1"]), 0)
        self.assertEqual(self.conn.execute("SELECT status FROM daily_picks WHERE id=?", (pick["id"],)).fetchone()[0], "open")
        self.assertNotIn("/sent\"", c.get("/today").text)
        self.assertNotIn("<button>Sent</button>", c.get("/today").text)
        self.assertNotIn("/sent", c.get("/status").text)


class FindEmailRoute(C2Base):
    def setUp(self):
        super().setUp()
        self.conn.execute("UPDATE people SET found_url='https://example.org/team' WHERE id=?", (self.ids["Rob"],))
        self.conn.commit()

    def test_found_saves_and_redrafts_as_email(self):
        f = FakeFetcher({"https://example.org/team": TEAM})
        c = self.made(fetcher=f)
        pick = self.pick_of("Rob")
        r = c.post(f"/today/{pick['id']}/find-email")
        self.assertEqual(r.status_code, 303)
        self.assertEqual(self.conn.execute("SELECT email FROM people WHERE id=?", (self.ids["Rob"],)).fetchone()[0],
                         "rob@example.org")
        page = c.get("/today").text
        self.assertIn("Email to rob@example.org", page)
        self.assertEqual(f.calls, ["https://example.org/team"])

    def test_found_removes_person_from_linkedin_lists(self):
        c = self.made(fetcher=FakeFetcher({"https://example.org/team": TEAM}))
        linkedin_flow.mark_requested(self.conn, self.ids["Rob"], DAY1)
        linkedin_flow.mark_accepted(self.conn, self.ids["Rob"], DAY1)
        c.post(f"/today/{self.pick_of('Rob')['id']}/find-email")
        page = c.get("/today").text
        self.assertNotIn(f"/people/{self.ids['Rob']}/messaged", page)
        self.assertNotIn(f"/people/{self.ids['Rob']}/accepted", page)
        self.assertEqual(linkedin_flow.connected_back(self.conn), [])

    def test_not_found_flashes(self):
        c = self.made(fetcher=FakeFetcher({"https://example.org/team": "<html></html>"}))
        pick = self.pick_of("Rob")
        r = c.post(f"/today/{pick['id']}/find-email")
        self.assertIn("msg=", r.headers["location"])
        self.assertIsNone(self.conn.execute("SELECT email FROM people WHERE id=?", (self.ids["Rob"],)).fetchone()[0])

    def test_button_only_without_email(self):
        c = self.made()
        page = c.get("/today").text
        self.assertEqual(page.count("/find-email"), 1)


class LinkedInRoutes(C2Base):
    def test_requested_holds_pick_and_shows_waiting(self):
        c = self.made()
        pick = self.pick_of("Rob")
        r = c.post(f"/today/{pick['id']}/requested")
        self.assertEqual(r.status_code, 303)
        p = self.conn.execute("SELECT li_request_at FROM people WHERE id=?", (self.ids["Rob"],)).fetchone()
        self.assertEqual(p[0], DAY1.isoformat())
        self.assertEqual(self.conn.execute("SELECT status FROM daily_picks WHERE id=?", (pick["id"],)).fetchone()[0], "open")
        self.assertIn(f"Request sent on {DAY1.isoformat()}, waiting", c.get("/today").text)

    def test_waiting_section_and_accepted_button(self):
        c = self.made()
        linkedin_flow.mark_requested(self.conn, self.ids["Rob"], DAY1)
        page = c.get("/status").text      # the waiting lists live on Status now
        self.assertIn("Waiting for LinkedIn acceptance", page)
        self.assertIn(f"/people/{self.ids['Rob']}/accepted", page)
        r = c.post(f"/people/{self.ids['Rob']}/accepted")
        self.assertEqual(r.status_code, 303)
        self.assertEqual(self.conn.execute("SELECT li_accepted_at FROM people WHERE id=?", (self.ids["Rob"],)).fetchone()[0],
                         DAY1.isoformat())

    def test_today_lists_who_has_not_accepted_yet(self):
        """LinkedIn does not always email an acceptance, so the button is where new connections are."""
        c = self.made()
        linkedin_flow.mark_requested(self.conn, self.ids["Rob"], DAY1)
        page = c.get("/today").text
        step = page[page.index('id="step-2"'):page.index('id="step-3"')]
        self.assertIn(f"/people/{self.ids['Rob']}/accepted", step)
        self.assertNotIn("No new connections", step)

    def test_the_tracker_says_requested_then_connected(self):
        c, rob = self.made(), self.ids["Rob"]
        self.conn.execute("UPDATE people SET in_tracker = 1 WHERE id = ?", (rob,))
        self.conn.commit()
        row = lambda: next(x for x in c.get("/people").text.split("<tr>") if f'href="/people/{rob}"' in x)
        self.assertIn("not messaged yet", row())
        linkedin_flow.mark_requested(self.conn, rob, DAY1)
        self.assertIn("LinkedIn request sent", row())
        self.assertIn("LinkedIn request sent", c.get("/people?q=request sent").text)
        c.post(f"/people/{rob}/accepted")
        self.assertIn('<span class="status">connected</span>', row())
        self.assertIn('<span class="status">connected</span>', c.get(f"/people/{rob}").text)
        c.post(f"/people/{rob}/messaged")
        self.assertIn('<span class="status">sent · connected</span>', row())

    def test_acceptances_are_looked_for_without_a_click(self):
        from fastapi.testclient import TestClient
        from jobsearch.web.app import create_app
        told, rob = [], self.ids["Rob"]
        linkedin_flow.mark_requested(self.conn, rob, DAY1)

        def accept(conn, today):
            linkedin_flow.mark_accepted(conn, rob, today)
            return [rob]
        app = create_app(self.db_path, today=lambda: DAY1, allowed_hosts=("testserver",), accept_check=accept,
                         mail_scan=lambda conn, day: None, notify=told.append)
        c = TestClient(app, follow_redirects=False)
        c.get("/people")
        for t in app.state.packet_threads:
            t.join(5)
        self.assertEqual(len(linkedin_flow.connected_back(self.conn)), 1)
        self.assertIn("accepted your LinkedIn request", told[0])
        self.assertIn("Rob", told[0])

    def test_no_answer_after_21_days(self):
        c = self.made()
        linkedin_flow.mark_requested(self.conn, self.ids["Rob"], DAY1 - timedelta(days=30))
        page = c.get("/status").text
        self.assertIn("No answer after 21 days", page)
        self.assertIn("Rob Recruiter", page)

    def test_connected_back_shows_message_and_profile_link(self):
        c = self.made()
        pick = self.pick_of("Rob")
        msg = Path(pick["draft_path"]).read_text(encoding="utf-8")
        linkedin_flow.mark_requested(self.conn, self.ids["Rob"], DAY1)
        linkedin_flow.mark_accepted(self.conn, self.ids["Rob"], DAY1)
        page = c.get("/today").text
        self.assertIn("2. Message connections", page)
        self.assertIn("https://www.linkedin.com/in/rob", page)
        self.assertIn("<textarea readonly", page)
        self.assertIn(msg.splitlines()[0].replace("&", "&amp;")[:20] if msg.strip() else "x", page)
        self.assertIn(f"/people/{self.ids['Rob']}/messaged", page)

    def test_messaged_logs_once_and_marks_pick_sent(self):
        c = self.made()
        pick = self.pick_of("Rob")
        linkedin_flow.mark_requested(self.conn, self.ids["Rob"], DAY1)
        linkedin_flow.mark_accepted(self.conn, self.ids["Rob"], DAY1)
        c.post(f"/people/{self.ids['Rob']}/messaged")
        c.post(f"/people/{self.ids['Rob']}/messaged")
        self.assertEqual(self.events(self.ids["Rob"]), 1)
        self.assertEqual(self.conn.execute("SELECT status FROM daily_picks WHERE id=?", (pick["id"],)).fetchone()[0], "sent")

    def test_messaged_without_acceptance_accepts_first(self):
        c = self.made()
        c.post(f"/people/{self.ids['Rob']}/messaged")
        self.assertEqual(self.conn.execute("SELECT li_accepted_at FROM people WHERE id=?", (self.ids["Rob"],)).fetchone()[0],
                         DAY1.isoformat())
        self.assertEqual(self.events(self.ids["Rob"]), 1)

    def test_old_sent_does_not_log_linkedin_pick(self):
        c = self.made()
        pick = self.pick_of("Rob")
        c.post(f"/today/{pick['id']}/sent")
        self.assertEqual(self.events(self.ids["Rob"]), 0)


class AcceptCheck(C2Base):
    def test_make_runs_check_and_failure_is_a_note(self):
        calls = []

        def boom(conn, today):
            calls.append(today)
            raise OSError("secret server text pw=hunter2")
        c = self.client(accept=boom)
        r = c.post("/today/make")
        self.assertEqual(r.status_code, 303)
        self.assertEqual(calls, [DAY1])
        loc = r.headers["location"]
        self.assertIn("LinkedIn+check+failed", loc)
        self.assertNotIn("hunter2", loc)
        self.assertNotIn("secret", loc)

    def test_make_check_success_marks_accepted(self):
        c = self.client()
        c.post("/today/make")
        linkedin_flow.mark_requested(self.conn, self.ids["Rob"], DAY1)
        calls = []
        c2 = self.client(accept=lambda conn, today: calls.append(1) or [])
        c2.post("/today/make")
        self.assertEqual(calls, [1])


class FinalFixes(C2Base):
    """C2 final review: I2 (manual email save is by id and leaves the LinkedIn flow), I4 (the stored LinkedIn
    message is folded away during the request step), M1 (connected-back row without a profile link)."""

    def test_manual_email_after_request_leaves_linkedin_flow(self):
        c = self.made()
        rob = self.ids["Rob"]
        pick = self.pick_of("Rob")
        c.post(f"/today/{pick['id']}/requested")
        r = c.post(f"/today/{pick['id']}/email", data={"email": "rob@example.org"})
        self.assertEqual(r.status_code, 303)
        row = self.conn.execute("SELECT email, li_request_at, li_accepted_at, li_message_path FROM people WHERE id=?",
                                (rob,)).fetchone()
        self.assertEqual(tuple(row), ("rob@example.org", None, None, None))
        # a stale "They accepted" click (or the Gmail check) must not put him back in the LinkedIn list
        c.post(f"/people/{rob}/accepted")
        self.assertIsNone(self.conn.execute("SELECT li_accepted_at FROM people WHERE id=?", (rob,)).fetchone()[0])
        self.assertEqual(linkedin_flow.connected_back(self.conn), [])
        page = c.get("/today").text
        self.assertNotIn(f"/people/{rob}/messaged", page)
        # a stale "I sent it on LinkedIn" post cannot mark the email pick sent
        c.post(f"/people/{rob}/messaged")
        self.assertEqual(self.events(rob), 0)
        self.assertEqual(self.conn.execute("SELECT status FROM daily_picks WHERE id=?", (pick["id"],)).fetchone()[0],
                         "open")
        self.assertIn("Email to rob@example.org", page)
        self.assertIn(f'action="/today/{pick["id"]}/send"', page)          # Approve & send path

    def test_manual_email_saved_by_id_not_name(self):
        c = self.made()
        rob = self.ids["Rob"]
        pick = self.pick_of("Rob")
        # a stored name that a name lookup misses (stray space) must still get the address, on this row only
        self.conn.execute("UPDATE people SET name='Rob Recruiter ' WHERE id=?", (rob,))
        self.conn.commit()
        c.post(f"/today/{pick['id']}/email", data={"email": "rob@example.org"})
        self.assertEqual(self.conn.execute("SELECT email FROM people WHERE id=?", (rob,)).fetchone()[0],
                         "rob@example.org")
        self.assertEqual(self.conn.execute("SELECT count(*) FROM people WHERE email='rob@example.org'").fetchone()[0], 1)

    def test_linkedin_message_folded_in_request_step(self):
        import re
        c = self.made()
        page = c.get("/today").text
        label = "Message for after they accept (don't add it as a connection note)"
        fold = r"<details>\s*<summary>" + re.escape(label) + r"</summary>(?:(?!</details>).)*action=\"/today/{}/edit\""
        rob_pick, ada_pick = self.pick_of("Rob"), self.pick_of("Ada A1")
        self.assertRegex(page, re.compile(fold.format(rob_pick["id"]), re.S))
        self.assertNotRegex(page, re.compile(fold.format(ada_pick["id"]), re.S))   # email draft stays open

    def test_connected_back_without_profile_uses_search_link(self):
        c = self.made()
        rob = self.ids["Rob"]
        self.conn.execute("UPDATE people SET profile_url=NULL WHERE id=?", (rob,))
        self.conn.commit()
        linkedin_flow.mark_requested(self.conn, rob, DAY1)
        linkedin_flow.mark_accepted(self.conn, rob, DAY1)
        page = c.get("/today").text
        section = page.split('id="step-2"', 1)[1].split('id="step-3"', 1)[0]
        self.assertIn(people.linkedin_search_url("Rob Recruiter", "Org S"), section)
