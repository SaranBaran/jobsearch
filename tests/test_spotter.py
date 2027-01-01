"""Gmail spotter: a benchmark of made-up emails (0 missed interviews), read-only IMAP, and the clicks on Status."""
import tempfile
import threading
import time
import unittest
from datetime import date
from email.message import EmailMessage
from pathlib import Path

from jobsearch import db, tracker
from jobsearch.agents import spotter
from tests.test_people_today import DAY1
from tests.test_web_c import WebBase

DAY = date(2027, 1, 4)
ICS = ("BEGIN:VCALENDAR\r\nMETHOD:REQUEST\r\nBEGIN:VEVENT\r\nDTSTART;TZID=Europe/London:20270112T1\r\n 43000\r\n"
       "SUMMARY:Chat\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")


def mail(frm, subject, body="", *, ics=None, bulk=False, html=False, mid=None):
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = frm, "me@example.org", subject
    m["Date"], m["Message-ID"] = "Mon, 04 Jan 2027 10:00:00 +0000", mid or f"<{abs(hash((frm, subject, body)))}@x>"
    if bulk:
        m["List-Unsubscribe"] = "<https://example.org/u>"
    m.set_content(body, subtype="html" if html else "plain")
    if ics:
        m.add_attachment(ics.encode(), maintype="text", subtype="calendar", filename="invite.ics")
    return m


# (expected kind or None, email)
INTERVIEWS = [
    mail("Lumen Optics Recruiting <no-reply@greenhouse.io>", "Interview with Lumen Optics", "Please book a time: https://calendly.com/x"),
    mail("Pat Lee <pat@lumenoptics.example>", "Next steps", "We'd love to schedule a call about your application. What is your availability next week?"),
    mail("Pat Lee <pat@lumenoptics.example>", "Lumen Optics", "Are you free for a 30 minute chat on January 12 at 2pm about the role?"),
    mail("Lumen Optics <jobs@ashbyhq.com>", "Update on your application", "<p>We would like to <b>invite you</b> to a phone screen.</p>", html=True),
    mail("Pat Lee <pat@lumenoptics.example>", "Invitation: Chat", "", ics=ICS),
    mail("HR <hr@lumenoptics.example>", "Ihre Bewerbung", "Wir möchten Sie zu einem Vorstellungsgespräch einladen: 12.01.2027 um 14:30 Uhr."),
    mail("Lumen Optics <no-reply@hackerrank.com>", "Lumen Optics online assessment", "You have been invited to complete a coding assessment for the role."),
    mail("Pat Lee <pat@lumenoptics.example>", "Thanks for applying!", "Thank you for applying. We would like to schedule an interview with you."),
    mail("Pat Lee <pat@lumenoptics.example>", "Your interview", "Unfortunately our interviewer is ill. Can we reschedule the interview?"),
]
MAYBE = [       # not surely about a job of hers: shown as "not sure", never dropped
    mail("Kim Park <kim@unknown.example>", "Interview availability", "Could you share your availability for an interview?"),
    mail("Lumen Optics <no-reply@ashbyhq.com>", "Thank you for applying!",
         "The next step is a short assessment, to see if your skills match.\nIf there is a fit, we will reach out."),
    mail("Kim Park <kim@unknown.example>", "Thursday", "Here is what to expect in your interview for the internship."),
]
REJECTIONS = [
    mail("Lumen Optics <no-reply@greenhouse.io>", "Your application to Lumen Optics", "Unfortunately, we have decided to move forward with other candidates."),
    mail("HR <hr@lumenoptics.example>", "Ihre Bewerbung", "Leider müssen wir Ihnen eine Absage erteilen."),
    mail("Lumen Optics <no-reply@ashbyhq.com>", "Thanks for your interest in Lumen Optics!",
         "We are not moving forward with your application, but we will reach out if a suitable role opens."),
    mail("Lumen Optics <no-reply@greenhouse.io>", "Application update", "After the interview stage, we will not be moving forward with your application."),
]
NOTHING = [
    # Automatic confirmations
    *(mail("Lumen Optics Hiring Team <no-reply@ashbyhq.com>", "Thank you for applying to Lumen Optics", f"Hi Alex,\nThank you for applying.\n{x}") for x in (
        "If your qualifications align with our needs, we'll be in touch to discuss the next steps in the process.",
        "We\u2019ve received your application - If there\u2019s a potential fit, someone from our team will reach out with next steps.",
        "We will review your application and get back to you if there are next steps.",
        "What happens next? We'll review your application and get in touch to let you know if we\u2019d like to get to know you better through an interview.",
        "We will review it. if you have not received a reply from us within 3 weeks, unfortunately your application has not been successful.\n"
        "If your application is not selected, be advised that we keep your CV for 2 years.")),
    mail("Lumen Optics <no-reply@greenhouse.io>", "Thank you for applying", "We received your application. If selected, we will contact you to schedule an interview."),
    mail("Shop <deals@shop.example>", "Schedule your delivery", "Unfortunately one item is late. Join us on zoom.", bulk=True),
    mail("Career News <news@tips.example>", "How to ace your interview", "Schedule a call with our coach about any role.", bulk=True),
    mail("Prof <prof@college.example>", "Class moved", "", ics=ICS),
    mail("LinkedIn Job Alerts <jobalerts-noreply@linkedin.com>", "Lumen Optics is hiring: interview soon", "schedule an interview for this role"),
    mail("Me <me@example.org>", "Re: Interview", "My availability for the interview is Monday."),
    mail("Friend <f@friends.example>", "Dinner?", "Are you free on January 12 at 7pm?"),
]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = db.connect(str(Path(self.tmp.name) / "t.db"))
        db.migrate(self.conn)
        self.org = tracker.get_or_create_org(self.conn, "Lumen Optics")
        self.opp = tracker.add_opportunity(self.conn, self.org, "Camera Intern", lists="summer")
        tracker.record_event(self.conn, "applied", opportunity_id=self.opp, at=DAY)
        self.ann = tracker.upsert_person(self.conn, "Ann Example", self.org, email="ann@lumenoptics.example")
        tracker.record_event(self.conn, "sent", person_id=self.ann, at=DAY)
        self.conn.commit()

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def look(self, m):
        return spotter.sort_mail(m, spotter.known(self.conn), {"me@example.org"})


class Benchmark(Base):
    def test_no_interview_is_missed(self):
        for m in INTERVIEWS:
            got = self.look(m)
            self.assertIsNotNone(got, m["Subject"])
            self.assertEqual((got["kind"], got["opportunity_id"]), ("interview", self.opp), m["Subject"])

    def test_unclear_ones_are_shown(self):
        for m in MAYBE:
            self.assertEqual((self.look(m) or {}).get("kind"), "unsure", m["Subject"])

    def test_rejections(self):
        for m in REJECTIONS:
            self.assertEqual((self.look(m) or {}).get("kind"), "rejection", m["Subject"])

    def test_other_mail_is_left_alone(self):
        for m in NOTHING:
            self.assertIsNone(self.look(m), m["Subject"])

    def test_dates(self):
        self.assertEqual(self.look(INTERVIEWS[2])["starts_at"], "2027-01-12 14:00")
        self.assertRegex(self.look(INTERVIEWS[4])["starts_at"], r"^2027-01-12 \d\d:30$")      # shown in this computer's time
        self.assertEqual(self.look(INTERVIEWS[5])["starts_at"], "2027-01-12 14:30")
        self.assertIsNone(self.look(INTERVIEWS[0])["starts_at"])
        for text, want in (("Thursday 7 January at 9:15", "2027-01-07 09:15"), ("on 2027-01-08 16:00", "2027-01-08 16:00"),
                           ("Feb 3rd, 2027 at 11 AM", "2027-02-03 11:00"), ("on March 2", "2027-03-02"),
                           ("since May 4, 2020", None), ("version 1.2.2027.5", None)):
            self.assertEqual(spotter.find_date(text, DAY), want, text)

    def test_reply_from_another_address_and_follow_up_hint(self):
        got = self.look(mail("Ann Example <ann.private@mail.example>", "Hello", "Nice to hear from you!"))
        self.assertEqual((got["kind"], got["person_id"]), ("reply", self.ann))
        got = self.look(mail("Ann Example <ann@lumenoptics.example>", "Re: Hi", "I am away. Please get back to me in February."))
        self.assertEqual((got["kind"], got["person_id"]), ("followup", self.ann))
        # A plain reply from the address she wrote to is already found by Today step 1.
        self.assertIsNone(self.look(mail("Ann Example <ann@lumenoptics.example>", "Re: Hi", "Nice to hear from you!")))


class FakeIMAP:
    """All Mail with these messages; any command that could change mail is an error."""
    def __init__(self, mails, validity=1):
        self.mails, self.validity, self.calls = dict(enumerate(mails, 1)), validity, []

    def list(self):
        return "OK", [b'(\\HasNoChildren) "/" "INBOX"', b'(\\All \\HasNoChildren) "/" "[Gmail]/T&APw-m Postalar"']

    def select(self, box, readonly=False):
        assert readonly
        self.box = box
        return "OK", [b"1"]

    def status(self, box, what):
        return "OK", [f'"x" (UIDVALIDITY {self.validity})'.encode()]

    def uid(self, cmd, *a):
        self.calls.append((cmd.lower(), *a))
        if cmd.lower() == "search":
            lo = int(a[a.index("UID") + 1].split(":")[0]) if "UID" in a else 1
            hits = [u for u in self.mails if u >= lo] or [max(self.mails)]           # the "n:*" quirk
            return "OK", [" ".join(map(str, hits)).encode()]
        assert cmd.lower() == "fetch" and "BODY.PEEK" in a[1]
        out = []
        for u in map(int, a[0].split(",")):
            raw = self.mails[u] if isinstance(self.mails[u], bytes) else self.mails[u].as_bytes()
            out += [(f"9 (UID {u} BODY[]<0> {{{len(raw)}}}".encode(), raw), b")"]
        return "OK", out

    def __getattr__(self, name):
        raise AssertionError(f"unexpected IMAP command {name}")


class Scan(Base):
    def rows(self):
        return self.conn.execute("SELECT * FROM mail_hits ORDER BY id").fetchall()

    def scan(self, imap):
        return spotter.scan(self.conn, imap, "me@example.org", {"me@example.org"}, DAY)

    def test_saves_matches_only_and_continues_where_it_stopped(self):
        imap = FakeIMAP([*NOTHING, INTERVIEWS[0], b"\xff\xfe broken"])
        self.assertEqual(self.scan(imap), {"read": len(NOTHING) + 2, "found": 1})
        self.assertIn("m Postalar", imap.box)                    # the All Mail folder, whatever its language
        self.assertEqual([r["subject"] for r in self.rows()], ["Interview with Lumen Optics"])
        self.assertLessEqual(len(self.rows()[0]["quote"]), 200)
        self.assertEqual(self.scan(imap), {"read": 0, "found": 0})
        imap.mails[99] = REJECTIONS[0]
        self.assertEqual(self.scan(imap), {"read": 1, "found": 1})
        imap.validity = 2                                        # Gmail renumbered: read again, no doubles
        self.scan(imap)
        self.assertEqual(len(self.rows()), 2)


class Clicks(WebBase):
    def setUp(self):
        super().setUp()
        tracker.record_event(self.conn, "applied", opportunity_id=self.opp, at=DAY1)

    def hit(self, kind="interview", **kw):
        row = {"message_id": f"<{kind}@x>", "received_at": "2027-01-04", "from_name": "Pat Lee", "subject": "Zebra call",
               "quote": "Are you free?", "kind": kind, "opportunity_id": self.opp, **kw}
        hid = self.conn.execute(f"INSERT INTO mail_hits ({','.join(row)}) VALUES ({','.join('?' * len(row))})",
                                list(row.values())).lastrowid
        self.conn.commit()
        return hid

    def state(self, hid):
        return self.conn.execute("SELECT status FROM mail_hits WHERE id = ?", (hid,)).fetchone()[0]

    def test_shown_on_status_and_today(self):
        self.hit(starts_at="2027-01-12 14:00")
        c = self.client()
        page = c.get("/status").text
        for x in ("Zebra call", "Looks like an interview", 'value="2027-01-12"', 'value="14:00"', "rfc822msgid"):
            self.assertIn(x, page)
        self.assertIn("1 suggestion from Gmail", c.get("/today").text)

    def test_scan_runs_in_the_background_at_most_every_15_minutes(self):
        from fastapi.testclient import TestClient
        from jobsearch.web.app import create_app
        calls, go = [], threading.Event()

        def scan(conn, day):
            calls.append(day)
            go.wait(10)
            return "Gmail check failed: OSError"
        c = TestClient(create_app(self.db_path, today=lambda: DAY1, allowed_hosts=("testserver",), mail_scan=scan,
                                  accept_check=lambda *a: [], reply_scan=lambda w: set()), follow_redirects=False)
        self.assertEqual(c.get("/status").status_code, 200)      # answers while the scan is still waiting
        self.assertEqual(c.get("/today").status_code, 200)
        go.set()
        for _ in range(100):
            if "Gmail check failed: OSError" in c.get("/status").text:
                break
            time.sleep(0.05)
        else:
            self.fail("the error is not shown")
        self.assertEqual(len(calls), 1)
        for _ in range(100):                                     # "Check Gmail again" does not wait 15 minutes
            c.post("/today/check")
            if len(calls) == 2:
                break
            time.sleep(0.05)
        self.assertGreaterEqual(len(calls), 2)

    def test_confirm_interview(self):
        hid = self.hit()
        c = self.client()
        for bad in ({"job": self.opp, "date": ""}, {"job": "", "date": "2027-01-12"}):
            r = c.post(f"/mail/{hid}/interview", data=bad)       # no date or no job: nothing is saved
            self.assertIn("msg=", r.headers["location"])
        self.assertEqual(self.state(hid), "open")
        for _ in range(2):                                       # a double click adds one
            c.post(f"/mail/{hid}/interview", data={"job": self.opp, "date": "2027-01-12", "time": "14:00"})
        rows = self.conn.execute("SELECT starts_at, source_message_id FROM interviews").fetchall()
        self.assertEqual([tuple(r) for r in rows], [("2027-01-12 14:00", "<interview@x>")])
        self.assertEqual(self.state(hid), "confirmed")

    def test_reject_reply_followup_dismiss(self):
        pid = tracker.upsert_person(self.conn, "Fay Follow", self.org_a)
        c = self.client()
        a, b, d, e = self.hit("rejection"), self.hit("reply", person_id=pid), self.hit("followup", person_id=pid), self.hit("unsure")
        c.post(f"/mail/{a}/rejected", data={"job": self.opp})
        self.assertEqual(self.conn.execute("SELECT status FROM opportunities WHERE id = ?", (self.opp,)).fetchone()[0], "rejected")
        c.post(f"/mail/{b}/reply")
        self.assertIn("Fay Follow", c.get("/today").text)
        c.post(f"/mail/{d}/followup", data={"date": "2027-02-01"})
        self.assertEqual(self.conn.execute("SELECT due_at FROM follow_ups WHERE person_id = ? AND done = 0", (pid,)).fetchone()[0], "2027-02-01")
        c.post(f"/mail/{e}/dismiss")
        self.assertEqual([self.state(x) for x in (a, b, d, e)], ["confirmed"] * 3 + ["dismissed"])
        self.assertNotIn("Zebra call", c.get("/status").text)


del WebBase         # imported base class: don't run its tests here

if __name__ == "__main__":
    unittest.main()
