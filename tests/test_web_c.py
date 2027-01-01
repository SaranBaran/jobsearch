"""Item C pages and buttons: applied, Dive Deeper, Laidlaw box, chain, Today edit / email / approve & send.
No network, no Keychain: reply check and SMTP are injected fakes (example.org addresses only)."""
import re
import unittest
from datetime import timedelta
from pathlib import Path

from jobsearch import tracker
from jobsearch.agents import chain, people, reviewer
from tests.test_mailer import FakeSMTP
from tests.test_people_score import CFG
from tests.test_people_today import DAY1, TodayBase

SENDER = "me@example.org"


class WebBase(TodayBase):
    def setUp(self):
        super().setUp()
        FakeSMTP.instances = []
        self.reply = lambda addresses, since: None
        self.smtp = FakeSMTP
        self.org_a = tracker.get_or_create_org(self.conn, "Org A")
        self.opp = tracker.add_opportunity(self.conn, self.org_a, "Research Intern", lists="summer")
        self.opp_long = tracker.add_opportunity(self.conn, self.org_a, "Staff Role", lists="long")
        self.conn.commit()

    def client(self, day=DAY1, reply=None, allowed_hosts=("testserver",)):
        from fastapi.testclient import TestClient
        from jobsearch.web.app import create_app
        send_kw = {"smtp_factory": lambda: FakeSMTP(), "password_fn": lambda a: "pw", "sender": SENDER,
                   "signature": "Sig", "signature_html": "", "reply_to": [], "bcc": ""}
        app = create_app(self.db_path, draft_kw=self.kw, people_cfg=CFG, today=lambda: day,
                         send_kw=send_kw, reply_check=reply or self.reply, allowed_hosts=allowed_hosts,
                         rundown_pick=lambda conn, d: [], reply_scan=lambda wanted: set(),
                         accept_check=lambda conn, today: [])       # never the real mailbox
        return TestClient(app, follow_redirects=False)

    def shown_hash(self, c, pick_id):
        """The draft hash the /today page puts in this pick's send form (what a click would post)."""
        page = c.get("/today").text
        m = re.search(rf'action="/today/{pick_id}/send">\s*<input type="hidden" name="draft_hash" value="([0-9a-f]+)"',
                      page)
        return m.group(1) if m else None

    def send(self, c, pick_id, **kw):
        return c.post(f"/today/{pick_id}/send", data={"draft_hash": self.shown_hash(c, pick_id) or ""}, **kw)

    def first_pick(self, slot=1):
        return self.conn.execute("SELECT * FROM daily_picks WHERE slot=? ORDER BY id DESC", (slot,)).fetchone()


class ScoutButtons(WebBase):
    def test_applied_button_marks_applied(self):
        r = self.client().post(f"/scout/{self.opp}/applied")
        self.assertEqual(r.status_code, 303)
        st = self.conn.execute("SELECT status FROM opportunities WHERE id=?", (self.opp,)).fetchone()[0]
        self.assertEqual(st, "applied")

    def test_dive_button_makes_pick_and_flashes_reason(self):
        self.client().post(f"/scout/{self.opp}/applied")
        r = self.client().post(f"/scout/{self.opp}/dive")
        self.assertEqual(r.status_code, 303)
        self.assertIn("msg=", r.headers["location"])
        row = self.conn.execute("SELECT * FROM daily_picks WHERE purpose='dive'").fetchone()
        self.assertIsNotNone(row)
        self.assertGreaterEqual(row["slot"], people.DIVE_SLOT_BASE)

    def test_laidlaw_route_sets_flag(self):
        c = self.client()
        r = c.post(f"/scout/{self.opp}/laidlaw", data={"on": "1"})
        self.assertEqual(r.status_code, 303)
        self.assertEqual(self.conn.execute("SELECT laidlaw FROM opportunities WHERE id=?", (self.opp,)).fetchone()[0], 1)
        c.post(f"/scout/{self.opp}/laidlaw", data={"on": "0"})
        self.assertEqual(self.conn.execute("SELECT laidlaw FROM opportunities WHERE id=?", (self.opp,)).fetchone()[0], 0)

    def test_dive_button_only_on_applied_rows(self):
        c = self.client()
        self.assertNotIn(f"/scout/{self.opp}/dive", c.get(f"/jobs/{self.opp}").text)
        c.post(f"/scout/{self.opp}/applied")
        self.assertIn(f"/scout/{self.opp}/dive", c.get(f"/jobs/{self.opp}").text)

    def test_dive_route_refuses_unapplied_job(self):
        r = self.client().post(f"/scout/{self.opp}/dive")
        self.assertEqual(r.status_code, 303)
        self.assertIn("applied", r.headers["location"])
        self.assertEqual(self.conn.execute("SELECT count(*) FROM daily_picks WHERE purpose='dive'").fetchone()[0], 0)

    def test_laidlaw_box_only_on_summer_rows(self):
        c = self.client()
        summer = c.get(f"/jobs/{self.opp}").text
        self.assertIn(f"/scout/{self.opp}/laidlaw", summer)
        self.assertIn(f"/scout/{self.opp}/applied", summer)
        long_ = c.get(f"/jobs/{self.opp_long}").text
        self.assertIn(f"/scout/{self.opp_long}/applied", long_)
        self.assertNotIn(f"/scout/{self.opp_long}/laidlaw", long_)


class ChainButtons(WebBase):
    def test_chain_start_and_give_up(self):
        c = self.client()
        r = c.post(f"/orgs/{self.org_a}/chain/start")
        self.assertEqual(r.status_code, 303)
        self.assertEqual(self.conn.execute("SELECT status FROM org_chains").fetchone()[0], "active")
        page = c.get(f"/jobs/{self.opp}").text       # the chain lives on the job and person pages
        self.assertIn("Org A", page)
        self.assertIn("next step: new_contact", page)
        r = c.post(f"/orgs/{self.org_a}/chain/give-up")
        self.assertEqual(r.status_code, 303)
        self.assertEqual(self.conn.execute("SELECT status FROM org_chains").fetchone()[0], "given_up")

    def test_chain_step_appears_on_today(self):
        c = self.client()
        self.org_a = tracker.get_or_create_org(self.conn, "Org F")     # not held by a daily pick today
        c.post(f"/orgs/{self.org_a}/chain/start")
        c.post("/today/make")
        row = self.conn.execute("SELECT * FROM daily_picks WHERE purpose='chain'").fetchone()
        self.assertIsNotNone(row)
        self.assertGreaterEqual(row["slot"], people.CHAIN_SLOT_BASE)
        self.assertEqual(row["org_id"], self.org_a)
        self.assertIn("Follow-ups due", c.get("/today").text)
        c.post("/today/make")                                   # again: still one open chain pick
        self.assertEqual(self.conn.execute("SELECT count(*) FROM daily_picks WHERE purpose='chain'").fetchone()[0], 1)

    def test_chain_with_nobody_left_pauses(self):
        org = tracker.get_or_create_org(self.conn, "Empty Org")
        self.conn.commit()
        c = self.client()
        c.post(f"/orgs/{org}/chain/start")
        c.post("/today/make")
        row = self.conn.execute("SELECT status, note FROM org_chains WHERE org_id=?", (org,)).fetchone()
        self.assertEqual(row["status"], "paused")
        self.assertEqual(row["note"], "nobody left at Empty Org: run people discover")
        self.assertEqual(self.conn.execute("SELECT count(*) FROM daily_picks WHERE org_id=?", (org,)).fetchone()[0], 0)

    def test_reply_check_failure_does_not_crash(self):
        def boom(addresses, since):
            raise OSError("secret-detail")
        c = self.client(reply=boom)
        pid = self.ids["Ada A1"]
        tracker.record_event(self.conn, "sent", person_id=pid, org_id=self.org_a, at=DAY1 - timedelta(days=11))
        self.conn.commit()
        c.post(f"/orgs/{self.org_a}/chain/start")
        r = c.post("/today/make")
        self.assertEqual(r.status_code, 303)
        self.assertIn("reply check failed", r.headers["location"].replace("%20", " ").replace("+", " "))
        self.assertNotIn("secret-detail", r.headers["location"])


class TodayButtons(WebBase):
    def make(self):
        c = self.client()
        c.post("/today/make")
        return c

    def test_edit_reruns_review(self):
        c = self.make()
        pick = self.first_pick()
        path = Path(pick["draft_path"])
        before = self.conn.execute("SELECT count(*) FROM reviews WHERE path=?", (str(path.resolve()),)).fetchone()[0]
        text = path.read_text(encoding="utf-8") + "\nEdited line.\n"
        r = c.post(f"/today/{pick['id']}/edit", data={"text": text})
        self.assertEqual(r.status_code, 303)
        self.assertIn("Edited line.", path.read_text(encoding="utf-8"))
        after = self.conn.execute("SELECT count(*) FROM reviews WHERE path=?", (str(path.resolve()),)).fetchone()[0]
        self.assertGreater(after, before)

    def test_edit_refuses_path_outside_drafts_dir(self):
        c = self.make()
        pick = self.first_pick()
        outside = Path(self.tmp.name) / "outside.txt"
        outside.write_text("keep", encoding="utf-8")
        self.conn.execute("UPDATE daily_picks SET draft_path=? WHERE id=?", (str(outside), pick["id"]))
        self.conn.commit()
        c.post(f"/today/{pick['id']}/edit", data={"text": "changed"})
        self.assertEqual(outside.read_text(encoding="utf-8"), "keep")

    def test_email_route_sets_address_and_redrafts_as_email(self):
        # make a LinkedIn-only pick: drop Rita's email so the recruiter slot is Rob
        self.conn.execute("UPDATE people SET email=NULL WHERE name='Rita Recruiter'")
        self.conn.commit()
        c = self.make()
        pick = self.first_pick(6)
        self.assertEqual(pick["person_id"], self.conn.execute("SELECT id FROM people WHERE name='Rita Recruiter'").fetchone()[0])
        r = c.post(f"/today/{pick['id']}/email", data={"email": "not an address"})
        self.assertEqual(r.status_code, 303)
        self.assertIsNone(self.conn.execute("SELECT email FROM people WHERE id=?", (pick["person_id"],)).fetchone()[0])
        old = self.first_pick(6)["draft_path"]
        r = c.post(f"/today/{pick['id']}/email", data={"email": "rita@example.org"})
        self.assertEqual(r.status_code, 303)
        self.assertEqual(self.conn.execute("SELECT email FROM people WHERE id=?", (pick["person_id"],)).fetchone()[0],
                         "rita@example.org")
        new = self.first_pick(6)["draft_path"]
        self.assertIn("rita@example.org", Path(new).read_text(encoding="utf-8"))
        self.assertNotEqual(old, new)

    def test_send_route_sends_one_passed_email_draft(self):
        c = self.make()
        pick = self.first_pick(6)
        path = Path(pick["draft_path"])
        self.assertIn(reviewer.current_status(self.conn, path), ("pass", "pass_with_ok"))
        h = self.shown_hash(c, pick["id"])
        self.assertEqual(h, reviewer.file_hash(path))
        r = c.post(f"/today/{pick['id']}/send", data={"draft_hash": h})
        self.assertEqual(r.status_code, 303)
        self.assertIn("msg=", r.headers["location"])
        self.assertEqual(len(FakeSMTP.instances), 1)
        self.assertEqual(len(FakeSMTP.instances[0].sent), 1)
        c.post(f"/today/{pick['id']}/send", data={"draft_hash": h})     # double click: nothing more
        self.assertEqual(sum(len(i.sent) for i in FakeSMTP.instances), 1)

    def test_send_route_refuses_edited_draft(self):
        c = self.make()
        pick = self.first_pick(6)
        Path(pick["draft_path"]).write_text(Path(pick["draft_path"]).read_text(encoding="utf-8") + "\nx\n",
                                            encoding="utf-8")
        r = c.post(f"/today/{pick['id']}/send",
                   data={"draft_hash": reviewer.file_hash(Path(pick["draft_path"]))})
        self.assertIn("edited", r.headers["location"].replace("%20", " ").replace("+", " "))
        self.assertEqual(sum(len(i.sent) for i in FakeSMTP.instances), 0)

    def test_send_route_refuses_stale_page(self):
        # The page showed one text; the file changed (and passed review again) before the click.
        c = self.make()
        pick = self.first_pick(6)
        path = Path(pick["draft_path"])
        stale = self.shown_hash(c, pick["id"])
        path.write_text(path.read_text(encoding="utf-8").replace("Best regards,", "Warm regards,"), encoding="utf-8")
        reviewer.save_report(self.conn, reviewer.Report(path=str(path.resolve()), kind="draft", verdict="pass",
                                                        file_hash=reviewer.file_hash(path)))
        r = c.post(f"/today/{pick['id']}/send", data={"draft_hash": stale})
        self.assertIn("draft changed since you looked", r.headers["location"].replace("%20", " ").replace("+", " "))
        self.assertEqual(sum(len(i.sent) for i in FakeSMTP.instances), 0)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM sends").fetchone()[0], 0)
        r = self.send(c, pick["id"])                            # reloaded page: the new text's hash
        self.assertEqual(sum(len(i.sent) for i in FakeSMTP.instances), 1)

    def test_send_route_without_hash_refuses(self):
        c = self.make()
        pick = self.first_pick(6)
        r = c.post(f"/today/{pick['id']}/send")
        self.assertIn("reload", r.headers["location"])
        self.assertEqual(sum(len(i.sent) for i in FakeSMTP.instances), 0)

    def test_send_button_hidden_until_review_pass(self):
        c = self.make()
        pick = self.first_pick(6)
        page = c.get("/today").text
        self.assertIn(f"/today/{pick['id']}/send", page)
        Path(pick["draft_path"]).write_text(Path(pick["draft_path"]).read_text(encoding="utf-8") + "\nx\n",
                                            encoding="utf-8")      # edited: verdict no longer current
        page = c.get("/today").text
        self.assertNotIn(f"/today/{pick['id']}/send", page)

    def test_send_button_hidden_for_linkedin_draft(self):
        self.conn.execute("UPDATE people SET email=NULL WHERE name='Rita Recruiter'")
        self.conn.commit()
        c = self.make()
        pick = self.first_pick(6)
        self.assertEqual(reviewer.current_status(self.conn, Path(pick["draft_path"])), "pass")
        self.assertNotIn(f"/today/{pick['id']}/send", c.get("/today").text)

    def test_no_bulk_send_form(self):
        c = self.make()
        page = c.get("/today").text
        actions = re.findall(r'<form[^>]*action="([^"]+)"', page)
        sends = [a for a in actions if a.endswith("/send")]
        self.assertEqual(len(sends), len(set(sends)))               # at most one send form per pick
        self.assertTrue(all(re.fullmatch(r"/today/\d+/send", a) for a in sends))
        self.assertFalse([a for a in actions if "all" in a.lower() or a == "/today/send"])

    def test_sections_and_link_labels(self):
        self.conn.execute("UPDATE people SET email=NULL, profile_url='https://www.linkedin.com/in/ada' "
                          "WHERE name='Ada A1'")
        self.conn.commit()
        c = self.make()
        page = c.get("/today").text
        self.assertIn("4. Reach out", page)
        self.assertIn("New people", page)
        self.assertNotIn("From Dive deeper", page)    # empty sub-groups collapse (no dive or chain picks here)
        self.assertNotIn("Follow-ups due", page)
        self.assertIn(">Profile<", page)        # Rob's direct linkedin.com/in link


class CrossSiteAndClosedPicks(WebBase):
    def setUp(self):
        super().setUp()
        self.c = self.client()
        self.c.post("/today/make")
        self.pick = self.first_pick(6)

    def sent(self):
        return sum(len(i.sent) for i in FakeSMTP.instances)

    def test_send_with_foreign_origin_is_refused(self):
        r = self.send(self.c, self.pick["id"], headers={"Origin": "https://evil.example"})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.sent(), 0)

    def test_send_with_cross_site_fetch_header_is_refused(self):
        r = self.send(self.c, self.pick["id"], headers={"Sec-Fetch-Site": "cross-site"})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.sent(), 0)

    def test_send_with_foreign_referer_is_refused(self):
        r = self.send(self.c, self.pick["id"], headers={"Referer": "https://evil.example/x"})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.sent(), 0)

    def test_send_with_same_origin_works(self):
        r = self.send(self.c, self.pick["id"], headers={"Origin": "http://testserver"})
        self.assertEqual(r.status_code, 303)
        self.assertEqual(self.sent(), 1)

    def test_same_origin_fetch_header_works(self):
        r = self.send(self.c, self.pick["id"], headers={"Sec-Fetch-Site": "same-origin"})
        self.assertEqual(r.status_code, 303)
        self.assertEqual(self.sent(), 1)

    def test_other_route_rejects_cross_site(self):
        r = self.c.post(f"/scout/{self.opp}/applied", headers={"Origin": "https://evil.example"})
        self.assertEqual(r.status_code, 403)
        st = self.conn.execute("SELECT status FROM opportunities WHERE id=?", (self.opp,)).fetchone()[0]
        self.assertNotEqual(st, "applied")

    def test_edit_send_email_on_sent_pick_change_nothing(self):
        h = self.shown_hash(self.c, self.pick["id"])
        people.mark_sent(self.conn, self.pick["id"], today=DAY1)
        path = Path(self.pick["draft_path"])
        before = path.read_text(encoding="utf-8")
        self.c.post(f"/today/{self.pick['id']}/edit", data={"text": "changed"})
        self.assertEqual(path.read_text(encoding="utf-8"), before)
        self.c.post(f"/today/{self.pick['id']}/send", data={"draft_hash": h})
        self.assertEqual(self.sent(), 0)
        self.c.post(f"/today/{self.pick['id']}/email", data={"email": "new@example.org"})
        self.assertEqual(self.conn.execute("SELECT email FROM people WHERE id=?",
                                           (self.pick["person_id"],)).fetchone()[0], "rita@example.org")


class HostCheck(WebBase):
    """DNS rebinding: a page on evil.example resolving to 127.0.0.1 sends Host: evil.example (same-origin to
    the browser). Only 127.0.0.1 / localhost on the server's own port are served, for every method."""

    def test_foreign_host_refused_on_get_and_post(self):
        c = self.client()
        self.assertEqual(c.get("/today", headers={"Host": "evil.example"}).status_code, 403)
        self.assertEqual(c.get("/status", headers={"Host": "evil.example:80"}).status_code, 403)
        r = c.post(f"/scout/{self.opp}/applied", headers={"Host": "evil.example"})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.conn.execute("SELECT status FROM opportunities WHERE id=?", (self.opp,)).fetchone()[0],
                         "new")

    def test_testserver_only_by_explicit_override(self):
        self.assertEqual(self.client(allowed_hosts=None).get("/today").status_code, 403)
        self.assertEqual(self.client().get("/today").status_code, 200)

    def test_loopback_hosts_on_own_port_allowed(self):
        c = self.client(allowed_hosts=None)          # TestClient's server port is 80
        for host in ("127.0.0.1", "localhost", "LOCALHOST", "127.0.0.1:80", "localhost:80"):
            self.assertEqual(c.get("/today", headers={"Host": host}).status_code, 200, host)
        for host in ("127.0.0.1:8000", "localhost:9999", "127.0.0.2"):
            self.assertEqual(c.get("/today", headers={"Host": host}).status_code, 403, host)

    def test_origin_null_refused(self):
        r = self.client().post(f"/scout/{self.opp}/applied", headers={"Origin": "null"})
        self.assertEqual(r.status_code, 403)

    def test_origin_from_other_localhost_port_refused(self):
        c = self.client(allowed_hosts=None)
        r = c.post(f"/scout/{self.opp}/applied", headers={"Host": "localhost", "Origin": "http://localhost:9999"})
        self.assertEqual(r.status_code, 403)
        r = c.post(f"/scout/{self.opp}/applied", headers={"Host": "localhost", "Origin": "http://LOCALHOST"})
        self.assertEqual(r.status_code, 303)


class ChainNever(WebBase):
    """A follow-up chain pick you answer with Never (or Not now) does not come back the next day."""

    def _followup_pick(self, c):
        org = tracker.get_or_create_org(self.conn, "Org F", hires_international="yes")
        pid = tracker.upsert_person(self.conn, "Fay Follow", org, email="fay@example.org", pool="ready")
        tracker.record_event(self.conn, "sent", person_id=pid, org_id=org, at=DAY1 - timedelta(days=11))
        self.conn.commit()
        c.post(f"/orgs/{org}/chain/start")
        c.post("/today/make")
        row = self.conn.execute("SELECT * FROM daily_picks WHERE purpose='chain' AND org_id=?", (org,)).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row["person_id"], pid)
        self.assertTrue(row["reason"].startswith("follow-up due"))
        return org, pid, row

    def _followups_for(self, pid):
        return self.conn.execute("SELECT count(*) FROM daily_picks WHERE purpose='chain' AND person_id=? "
                                 "AND reason LIKE 'follow-up%'", (pid,)).fetchone()[0]

    def test_never_on_followup_not_recreated(self):
        c = self.client()
        org, pid, row = self._followup_pick(c)
        c.post(f"/today/{row['id']}/never")
        for d in (1, 2, 5):
            self.client(day=DAY1 + timedelta(days=d)).post("/today/make")
        self.assertEqual(self._followups_for(pid), 1)

    def test_not_now_on_followup_not_recreated(self):
        c = self.client()
        org, pid, row = self._followup_pick(c)
        c.post(f"/today/{row['id']}/not-now")
        self.client(day=DAY1 + timedelta(days=1)).post("/today/make")
        self.assertEqual(self._followups_for(pid), 1)
