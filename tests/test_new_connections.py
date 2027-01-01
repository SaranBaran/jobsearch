"""New LinkedIn connections without a noted request: pasted names, their messages, and the list on Today.
Fakes only: no network, no IMAP."""
from datetime import timedelta
from pathlib import Path

from jobsearch import tracker
from jobsearch.agents import linkedin_flow as lf, outreach, people
from tests.test_people_score import CFG
from tests.test_people_today import DAY1, TodayBase
from tests.test_web_c2 import C2Base


class NewConnections(TodayBase):
    def connect(self, name, org=None, role=None, day=DAY1, **kw):
        org_id = tracker.get_or_create_org(self.conn, org, hires_international="yes") if org else None
        pid = tracker.upsert_person(self.conn, name, org_id, role=role, relationship="LinkedIn", in_tracker=1, **kw)
        lf.mark_accepted(self.conn, pid, day)
        return pid

    def write(self, day=DAY1):
        people.write_connection_messages(self.conn, CFG, day, self.kw)

    def row(self, pid):
        return self.conn.execute("SELECT * FROM people WHERE id = ?", (pid,)).fetchone()

    def body(self, pid):
        return Path(self.row(pid)["li_message_path"]).read_text(encoding="utf-8").split("-" * 60)[1]

    def names(self, day=DAY1):
        return [p["name"] for p in lf.new_connections(self.conn, day)]

    def test_listed_for_a_week_until_messaged(self):
        ana = self.connect("Ana New")
        self.connect("Old Friend", day=DAY1 - timedelta(days=lf.NEW_DAYS))
        self.assertEqual(self.names(), ["Ana New"])
        self.assertEqual(self.names(DAY1 + timedelta(days=lf.NEW_DAYS)), [])
        lf.mark_messaged(self.conn, ana, DAY1)
        self.assertEqual(self.names(), [])

    def test_not_listed_when_contacted_requested_never_or_waiting_on_today(self):
        self.connect("Sent Already", status="sent")
        self.connect("Never Again", pool="dismissed")
        lf.mark_requested(self.conn, req := self.connect("Asked Before"), DAY1)
        lf.mark_accepted(self.conn, req, DAY1)
        pick = self.connect("On Today")
        self.conn.execute("INSERT INTO daily_picks (date, slot, kind, person_id) VALUES (?, 1, 'person', ?)", (DAY1.isoformat(), pick))
        self.assertEqual(self.names(), [])

    def test_message_without_a_company_has_no_gap(self):
        ana = self.connect("Ana New")
        self.write()
        self.assertIn("Hello Ana,", self.body(ana))
        self.assertIn("I would love to hear about your work.", self.body(ana))
        self.assertNotIn("[", self.body(ana))

    def test_message_uses_company_and_job_title_not_the_whole_headline(self):
        ana = self.connect("Ana New", "Org N", "Software Engineer - Org N | Speaker, Dreamer & 3D")
        self.write()
        self.assertIn("your role as Software Engineer.", self.body(ana))
        self.assertIn("I am interested in Org N, and I would love to hear about your work there.", self.body(ana))
        self.assertNotIn("Dreamer", self.body(ana))

    def test_no_linkedin_message_has_her_name_and_emails_still_do(self):
        name, ada = "My name is", self.ids["Ada A1"]
        for kind in ("informational", "inquiry", "recruiter", "applied-lead", "followup"):
            for channel in ("linkedin", "email"):
                r = outreach.draft(self.conn, ada, kind=kind, channel=channel, today=DAY1, log_event=False,
                                   applied_for="Research Intern" if kind == "applied-lead" else None, **self.kw)
                body, me = r.path.read_text(encoding="utf-8").split("-" * 60)[1], self.her_name()
                if channel == "email":
                    self.assertIn(me, body, kind)
                    continue
                self.assertNotIn(me, body, kind)
                self.assertNotIn(name, body, kind)
                self.assertNotIn("regards", body, kind)
                self.assertTrue(body.startswith("\nHello "), kind)

    def her_name(self):
        from tests.test_people_today import FACTS, PROFILE
        return next(f["text"] for f in FACTS["facts"] if f["id"] == PROFILE["name"])

    def test_the_message_says_what_interests_her_and_the_reviewer_accepts_it(self):
        ana = self.connect("Ana New", "Org N")
        lf.set_company(self.conn, ana, "", "its Kelp Atlas of seabed images.", "https://org-n.example/about")
        self.write()
        self.assertIn("I am interested in Org N, especially its Kelp Atlas of seabed images, and I would", self.body(ana))
        verdict = self.conn.execute("SELECT verdict FROM reviews ORDER BY id DESC LIMIT 1").fetchone()[0]
        self.assertEqual(verdict, "pass")
        for kind in ("inquiry", "recruiter", "applied-lead"):
            r = outreach.draft(self.conn, ana, kind=kind, channel="linkedin", today=DAY1, log_event=False, applied_for="Intern", **self.kw)
            self.assertIn("I am interested in Org N, especially its Kelp Atlas of seabed images. ", r.path.read_text(encoding="utf-8"))

    def test_skip_takes_them_off_today_and_frees_the_company(self):
        ana, ben = self.connect("Ana New", "Org N"), self.connect("Ben New", "Org N")
        self.write()
        lf.skip(self.conn, ana, DAY1)
        self.assertEqual(self.names(), ["Ben New"])
        self.write()
        self.assertIn("Hello Ben,", self.body(ben))
        lf.unskip(self.conn, ana, DAY1 + timedelta(days=30))
        self.assertEqual(self.names(DAY1 + timedelta(days=30)), ["Ana New"])
        lf.mark_requested(self.conn, ana, DAY1)
        lf.mark_accepted(self.conn, ana, DAY1)
        lf.skip(self.conn, ana, DAY1)
        self.assertEqual(lf.connected_back(self.conn), [])

    def test_research_uses_only_what_a_page_says(self):
        from jobsearch.agents import people_search as ps
        page = {"url": "https://org-n.example/about", "title": "Org N", "content": "Org N maps kelp forests from seabed images."}
        sent = []
        def look(reply, results=(page,)):
            http = lambda url, body, headers, timeout: sent.append(body) or {"results": list(results)}
            return ps.about_company("Org N", "Engineer", lambda m: reply, key_fn=lambda: "k", http=http)
        self.assertEqual(look("INTEREST: its maps of kelp forests from seabed images."),
                         ("its maps of kelp forests from seabed images", "https://org-n.example/about"))
        self.assertEqual(look("its maps of kelp forests")[0], "its maps of kelp forests")      # the label is often left out
        self.assertEqual(look("INTEREST: its rockets for lunar mining"), ("", ""))
        self.assertEqual(look("INTEREST: none"), ("", ""))
        self.assertEqual(look("INTEREST: its maps of kelp", [dict(page, title="Other", content="maps of kelp")]), ("", ""))
        self.assertIn('"exclude_domains": ["linkedin.com"]', sent[0])

    def test_a_headline_from_the_people_search_is_not_a_role(self):
        r = lambda role: outreach.role_words(outreach.Recipient(1, None, "Ana New", "Org N", role))
        self.assertEqual(r("MBA Project Mgmt/Operations Management/ Engineer Administration/ People Leader"), "")
        self.assertEqual(r("Data Engineer at Org N | Speaker"), "Data Engineer")
        self.assertEqual(r("AI Governance Fellow"), "AI Governance Fellow")
        r2 = outreach.Recipient(1, None, "Ana New", "Org N", "AI Governance Fellow", relationship="LinkedIn")
        self.assertEqual(outreach.role_words(r2), "AI Governance Fellow")

    def test_someone_who_accepts_without_a_stored_message_gets_one(self):
        ana = self.connect("Ana New", "Org N")
        lf.mark_requested(self.conn, ana, DAY1)
        lf.mark_accepted(self.conn, ana, DAY1)
        self.conn.execute("INSERT INTO daily_picks (date, slot, kind, person_id, org_id) VALUES (?, 1, 'person', ?, ?)",
                          (DAY1.isoformat(), ana, self.row(ana)["org_id"]))
        self.write()
        self.assertIn("Hello Ana,", self.body(ana))

    def test_written_once_and_no_second_message_to_the_same_company(self):
        ana, ben = self.connect("Ana New", "Org N"), self.connect("Ben New", "Org N")
        self.write()
        first = self.row(ana)["li_message_path"]
        self.write()
        self.assertEqual(self.row(ana)["li_message_path"], first)
        self.assertIsNone(self.row(ben)["li_message_path"])
        self.assertIn("still waiting", people.connection_blocked(self.conn, self.row(ben), DAY1))

    def test_pacing_blocks_the_message(self):
        ana = self.connect("Ana New", "Org N")
        tracker.record_event(self.conn, "sent", org_id=self.row(ana)["org_id"], at=DAY1)
        self.write()
        self.assertIsNone(self.row(ana)["li_message_path"])
        self.assertIn("pacing", people.connection_blocked(self.conn, self.row(ana), DAY1))

    def test_linkedin_message_even_when_an_email_is_known(self):
        ana = self.connect("Ana New", "Org N", email="ana@example.org")
        self.write()
        self.assertIn("linkedin", self.row(ana)["li_message_path"])

    def test_paste_names_with_and_without_company(self):
        said = lf.add_pasted(self.conn, "Ana New\n\n  Cy Blank , Org N \n", DAY1)
        self.assertEqual(said, "Added 2")
        self.assertEqual(self.names(), ["Ana New", "Cy Blank"])
        cy = self.conn.execute("SELECT g.name FROM people p JOIN organizations g ON g.id = p.org_id WHERE p.name = 'Cy Blank'").fetchone()
        self.assertEqual(cy[0], "Org N")

    def test_paste_again_adds_only_the_missing_company_and_rewrites_the_message(self):
        lf.add_pasted(self.conn, "Ana New", DAY1)
        self.write()
        said = lf.add_pasted(self.conn, "Ana New, Org N", DAY1)
        self.assertIn("company added", said)
        self.assertEqual(self.names(), ["Ana New"])
        self.write()
        ana = self.conn.execute("SELECT id FROM people WHERE name = 'Ana New'").fetchone()[0]
        self.assertIn("I am interested in Org N", self.body(ana))
        self.assertIn("already connected: Ana New", lf.add_pasted(self.conn, "Ana New, Org Z", DAY1))

    def test_paste_says_when_it_cannot_tell_who(self):
        self.connect("Twin Name", "Org N")
        self.conn.execute("UPDATE people SET li_accepted_at = NULL")
        tracker.upsert_person(self.conn, "Twin Name", tracker.get_or_create_org(self.conn, "Org O"), in_tracker=1)
        self.assertIn("not added: Twin Name", lf.add_pasted(self.conn, "Twin Name", DAY1))

    def test_a_phd_student_is_not_greeted_as_dr(self):
        r = lambda role: outreach.default_salutation(outreach.Recipient(1, None, "Ana New", "", role))
        self.assertEqual(r("PhD Candidate at Org N"), "Ana")
        self.assertEqual(r("Research lead, PhD"), "Dr. New")


class Pages(C2Base):
    def step2(self, c):
        page = c.get("/today").text
        return page[page.index('id="step-2"'):page.index('id="step-3"')]

    def test_paste_on_people_then_message_on_today_then_sent(self):
        c = self.client()
        self.assertIn('action="/people/connected"', c.get("/people").text)
        r = c.post("/people/connected", data={"names": "Ana New"})
        self.assertEqual(r.status_code, 303)
        step = self.step2(c)
        self.assertIn("Ana New", step)
        self.assertIn("Hello Ana,", step)
        ana = self.conn.execute("SELECT id FROM people WHERE name = 'Ana New'").fetchone()[0]
        c.post(f"/people/{ana}/messaged")
        self.assertEqual(self.events(ana), 1)
        self.assertNotIn(f'id="conn-{ana}"', self.step2(c))

    def test_add_the_company_research_it_and_skip(self):
        c = self.client(company_about=lambda org, role, ask: ("its maps of kelp", "https://org-n.example/about"))
        c.post("/people/connected", data={"names": "Ana New"})
        ana = self.conn.execute("SELECT id FROM people WHERE name = 'Ana New'").fetchone()[0]
        self.assertIn("Where do they work?", self.step2(c))
        c.post(f"/people/{ana}/company", data={"company": "Org N", "interest": ""})
        self.assertIn("I am interested in Org N, and I would", self.step2(c))
        c.post(f"/people/{ana}/company", data={"research": "1", "interest": ""})
        self.assertIn("I am interested in Org N, especially its maps of kelp, and", self.step2(c))
        self.assertIn('href="https://org-n.example/about"', self.step2(c))
        c.post(f"/people/{ana}/company", data={"interest": "how it counts seals"})
        self.assertIn("especially how it counts seals, and", self.step2(c))
        self.assertNotIn("this page</a>", self.step2(c))
        c.post(f"/people/{ana}/skip")
        self.assertNotIn(f'id="conn-{ana}"', self.step2(c))
        self.assertIn("Put back on Today", c.get(f"/people?show=rest&sel={ana}").text)
        c.post(f"/people/{ana}/skip", data={"undo": "1"})
        self.assertIn(f'id="conn-{ana}"', self.step2(c))

    def test_a_blocked_message_says_why(self):
        c = self.client()
        c.post("/people/connected", data={"names": "Ana New, Org N\nBen New, Org N"})
        self.assertIn("No message yet: another message to this place is still waiting", self.step2(c))

    def test_connections_from_email_get_their_message_in_the_check(self):
        def accept(conn, today):
            pid = tracker.upsert_person(conn, "Ana New", None, relationship="LinkedIn", in_tracker=1)
            lf.mark_accepted(conn, pid, today)
            return [pid]
        c = self.client(accept=accept)
        c.post("/today/check")
        self.assertIn("Hello Ana,", self.step2(c))

    def test_sent_with_a_known_email_is_logged(self):
        pid = tracker.upsert_person(self.conn, "Ana New", None, relationship="LinkedIn", in_tracker=1, email="ana@example.org")
        lf.mark_accepted(self.conn, pid, DAY1)
        people.write_connection_messages(self.conn, CFG, DAY1, self.kw)
        self.client().post(f"/people/{pid}/messaged")
        self.assertEqual(self.events(pid), 1)


del TodayBase, C2Base      # imported base classes: don't run their tests here
