"""Stage 1 tests (stdlib unittest, no extra dependency): python -m unittest discover -s tests -v"""
import os
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

import openpyxl

from jobsearch import db, tracker
from jobsearch.io.xlsx_export import export_xlsx
from jobsearch.io.xlsx_import import import_xlsx


def fresh():
    conn = db.connect(":memory:")
    db.migrate(conn)
    return conn


def make_fixture(path):
    """A made-up tracker with deliberately messy headers. NOT your real file."""
    wb = openpyxl.Workbook()
    ws = wb.active; ws.title = "Networking Tracker"
    ws.append(["Networking Tracker 2026"])  # title row above the header, like many hand-made sheets
    ws.append(["Name", "Company", "Title", "LinkedIn URL", "Status", "Date Sent", "Follow-up", "Notes", "Priority"])
    ws.append(["Ada Example", "Example Lab", "PI", "https://example.org/ada", "Messaged", datetime(2026, 12, 1), datetime(2026, 12, 10), "met at talk", "high"])
    ws.append(["Bo Sample", "Sample Org", "Engineer", None, "call scheduled", "12/03/2026", None, None, "low"])
    ws.append(["Cy Weird", "Sample Org", None, None, "pondering", "not a date", None, None, None])
    ws.append([None, None, None, None, None, None, None, None, None])
    wl = wb.create_sheet("Warm Leads")
    wl.append(["Name", "Organization", "How we know", "Status"])
    wl.append(["Dee Warm", "Example Lab", "alumni", "to contact"])
    wo = wb.create_sheet("Organizations")
    wo.append(["Organization", "Type", "Website", "Visa", "Deadline note"])
    wo.append(["Example Lab", "lab", "https://example.org", "yes", "rolling"])
    wo.append(["Sample Org", "nonprofit", None, "US citizens only", None])
    wb.save(path)


class TrackerRules(unittest.TestCase):
    def setUp(self):
        self.c = fresh()
        self.org = tracker.get_or_create_org(self.c, "Lab A", hires_international="yes")
        self.p1 = tracker.upsert_person(self.c, "Ann", self.org)
        self.p2 = tracker.upsert_person(self.c, "Ben", self.org)
        self.addCleanup(self.c.close)

    def test_sent_sets_status_and_followup(self):
        tracker.record_event(self.c, "sent", person_id=self.p1, at="2026-12-01")
        row = self.c.execute("SELECT status, last_contacted FROM people WHERE id=?", (self.p1,)).fetchone()
        self.assertEqual((row["status"], row["last_contacted"]), ("sent", "2026-12-01"))
        due = tracker.followups_due(self.c, today=date(2026, 12, 12))
        self.assertEqual([f["person"] for f in due], ["Ann"])  # 10 days after Dec 1 = Dec 11

    def test_reply_closes_followup_and_status_never_goes_back(self):
        tracker.record_event(self.c, "sent", person_id=self.p1, at="2026-12-01")
        tracker.record_event(self.c, "replied", person_id=self.p1, at="2026-12-03")
        tracker.record_event(self.c, "drafted", person_id=self.p1, at="2026-12-04")
        self.assertEqual(self.c.execute("SELECT status FROM people WHERE id=?", (self.p1,)).fetchone()[0], "replied")
        self.assertEqual(tracker.followups_due(self.c, today=date(2027, 1, 1)), [])

    def test_org_pacing_blocks_second_person_then_releases(self):
        tracker.record_event(self.c, "sent", person_id=self.p1, at="2026-12-01")
        blocked = tracker.can_contact(self.c, self.org, self.p2, today=date(2026, 12, 8))
        self.assertFalse(blocked.ok)
        self.assertIn("2026-12-15", blocked.reasons[0])
        self.assertTrue(tracker.can_contact(self.c, self.org, self.p2, today=date(2026, 12, 15)).ok)

    def test_work_auth_flags(self):
        o = tracker.get_or_create_org(self.c, "No Visa Inc", hires_international="no")
        r = tracker.can_contact(self.c, o)
        self.assertTrue(r.ok)
        self.assertIn("not hiring international", r.warnings[0])
        u = tracker.get_or_create_org(self.c, "Mystery Co")
        self.assertIn("not checked", tracker.can_contact(self.c, u).warnings[0])

    def test_unknown_event_rejected(self):
        with self.assertRaises(ValueError):
            tracker.record_event(self.c, "ghosted", person_id=self.p1)

    def test_deadlines_window(self):
        tracker.add_opportunity(self.c, self.org, "Soon", deadline="2026-12-25")
        tracker.add_opportunity(self.c, self.org, "Later", deadline="2027-03-01")
        got = tracker.deadlines_soon(self.c, today=date(2026, 12, 21))
        self.assertEqual([d["title"] for d in got], ["Soon"])


class XlsxRoundTrip(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.src = Path(self.tmp.name) / "in.xlsx"
        make_fixture(self.src)
        self.c = fresh()
        self.report = import_xlsx(self.c, self.src)

    def tearDown(self):
        self.c.close()
        self.tmp.cleanup()

    def test_counts_and_unmapped(self):
        self.assertEqual(self.report["people"], 4)  # 3 main + 1 warm; blank row skipped
        self.assertEqual(self.report["orgs"], 2)
        self.assertIn("Priority", self.report["unmapped_columns"]["Networking Tracker"])
        self.assertIn("Deadline note", self.report["unmapped_columns"]["Organizations"])

    def test_values(self):
        g = lambda n: self.c.execute("SELECT * FROM people WHERE name=?", (n,)).fetchone()
        self.assertEqual((g("Ada Example")["status"], g("Ada Example")["last_contacted"]), ("sent", "2026-12-01"))
        self.assertEqual((g("Bo Sample")["status"], g("Bo Sample")["last_contacted"]), ("call booked", "2026-12-03"))  # month-first
        self.assertEqual(g("Cy Weird")["status"], "new")
        self.assertEqual(g("Dee Warm")["warm"], 1)
        self.assertTrue(any("not recognized" in w for w in self.report["warnings"]))
        self.assertTrue(any("could not read date" in w for w in self.report["warnings"]))
        orgs = {r["name"]: r for r in self.c.execute("SELECT * FROM organizations")}
        self.assertEqual(orgs["Example Lab"]["hires_international"], "yes")
        self.assertEqual(orgs["Sample Org"]["hires_international"], "unknown")
        self.assertEqual(orgs["Sample Org"]["sponsorship_notes"], "US citizens only")

    def test_import_is_idempotent(self):
        n = lambda t: self.c.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
        before = (n("people"), n("organizations"), n("events"), n("follow_ups"))
        import_xlsx(self.c, self.src)
        self.assertEqual(before, (n("people"), n("organizations"), n("events"), n("follow_ups")))

    def test_round_trip_keeps_headers_extras_and_sheets(self):
        out = Path(self.tmp.name) / "out.xlsx"
        export_xlsx(self.c, out)
        wb = openpyxl.load_workbook(out)
        self.assertEqual(wb.sheetnames, ["Networking Tracker", "Warm Leads", "Organizations"])
        main = list(wb["Networking Tracker"].iter_rows(values_only=True))
        self.assertEqual(main[0][0], "Networking Tracker 2026")  # title row above the header is preserved
        self.assertEqual(main[1], ("Name", "Company", "Title", "LinkedIn URL", "Status", "Date Sent", "Follow-up", "Notes", "Priority"))
        ada = next(r for r in main if r[0] == "Ada Example")
        self.assertEqual((ada[1], ada[4], ada[8]), ("Example Lab", "Messaged", "high"))  # original wording kept
        self.assertEqual(ada[5].date(), date(2026, 12, 1))
        warm = list(wb["Warm Leads"].iter_rows(values_only=True))
        self.assertEqual([r[0] for r in warm], ["Name", "Dee Warm"])
        # Re-importing our own export must give the same data back.
        c2 = fresh()
        self.addCleanup(c2.close)
        r2 = import_xlsx(c2, out)
        self.assertEqual(r2["people"], 4)
        self.assertEqual(c2.execute("SELECT status FROM people WHERE name='Bo Sample'").fetchone()[0], "call booked")


class WebSmoke(unittest.TestCase):
    def test_pages_and_mark_sent(self):
        from fastapi.testclient import TestClient
        from jobsearch.web.app import create_app
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "t.db"
            client = TestClient(create_app(path, allowed_hosts=("testserver",)))
            r = client.post("/people", data={"name": "Eve Test", "org": "Lab Z", "warm": "true"}, follow_redirects=False)
            self.assertEqual(r.status_code, 303)
            page = client.get("/status").text
            self.assertIn("Eve Test", page)
            self.assertIn("Not messaged yet", page)
            c = db.connect(path)
            pid = c.execute("SELECT id FROM people").fetchone()[0]
            client.post(f"/people/{pid}/event", data={"etype": "sent"}, follow_redirects=False)
            self.assertEqual(c.execute("SELECT status FROM people WHERE id=?", (pid,)).fetchone()[0], "sent")
            c.close()


if __name__ == "__main__":
    unittest.main()
