"""Layout of the university networking template: one tab, instruction text above the headers."""
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

import openpyxl

from jobsearch import db, tracker
from jobsearch.io.xlsx_export import export_xlsx
from jobsearch.io.xlsx_import import import_xlsx

HEADERS = ["Name", "Company", "Job Title", "Seniority Level", "Contact Information", "Connection Source",
           "Date of Initial Contact", "Method of Contact", "Response Status", "Follow-up Date",
           "Meeting Date/Time", "Topics Discussed", "Next Steps", "Additional Notes"]


def make(path):
    wb = openpyxl.Workbook()
    ws = wb.active; ws.title = "Application Tracker"
    ws.append(["This spreadsheet accompanies our practical guide...\nTips..."])
    ws.append([])
    ws.append(HEADERS)
    ws.append(["Pat Example", "Example Lab", "intern", "Senior", "pat@example.org", "Other",
               datetime(2026, 6, 16), "Email", "Connected", "see notes", None, "research", "send CV", "met once"])
    ws.append(["Quinn Sample", "Sample Org", None, None, "https://example.org/quinn", "Alumni",
               datetime(2026, 7, 1), "LinkedIn", "Some odd text", datetime(2026, 7, 15), None, None, None, None])
    ws.append(["Robin Blank", "Sample Org", None, None, None, None, None, None, None, None, None, None, None, None])
    for _ in range(50):
        ws.append([None] * 14)   # pre-formatted empty rows
    wb.save(path)


class TemplateLayout(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.src = Path(self.tmp.name) / "t.xlsx"
        make(self.src)
        self.c = db.connect(":memory:"); db.migrate(self.c)
        self.r = import_xlsx(self.c, self.src)

    def tearDown(self):
        self.c.close(); self.tmp.cleanup()

    def get(self, n):
        return self.c.execute("SELECT * FROM people WHERE name=?", (n,)).fetchone()

    def test_single_tab_header_row_three(self):
        self.assertEqual(self.r["people"], 3)
        self.assertEqual(self.r["sheets_used"], {"Application Tracker": "people"})
        self.assertEqual(self.r["unmapped_columns"]["Application Tracker"],
                         ["Seniority Level", "Method of Contact", "Meeting Date/Time", "Topics Discussed", "Next Steps"])

    def test_mapping(self):
        pat = self.get("Pat Example")
        self.assertEqual((pat["status"], pat["email"], pat["relationship"], pat["last_contacted"], pat["notes"]),
                         ("replied", "pat@example.org", "Other", "2026-06-16", "met once"))
        q = self.get("Quinn Sample")
        self.assertEqual(q["status"], "sent")                      # odd status + contact date => sent
        self.assertEqual(q["profile_url"], "https://example.org/quinn")
        self.assertEqual(self.get("Robin Blank")["status"], "new")
        self.assertTrue(any("could not read date" in w for w in self.r["warnings"]))

    def test_round_trip_keeps_preamble_wording_and_text_cells(self):
        out = Path(self.tmp.name) / "o.xlsx"
        export_xlsx(self.c, out)
        ws = openpyxl.load_workbook(out)["Application Tracker"]
        rows = list(ws.iter_rows(values_only=True))
        self.assertTrue(rows[0][0].startswith("This spreadsheet accompanies"))
        self.assertEqual(list(rows[2]), HEADERS)
        self.assertEqual(rows[3][0], "Pat Example")   # data starts right under the header
        pat = next(r for r in rows if r[0] == "Pat Example")
        self.assertEqual((pat[8], pat[9], pat[12], pat[3]), ("Connected", "see notes", "send CV", "Senior"))
        # after the app changes the status, canonical wording is written instead
        tracker.record_event(self.c, "call booked", person_id=self.get("Pat Example")["id"])
        export_xlsx(self.c, out)
        rows = list(openpyxl.load_workbook(out)["Application Tracker"].iter_rows(values_only=True))
        self.assertEqual(next(r for r in rows if r[0] == "Pat Example")[8], "call booked")

    def test_reimport_of_export_is_stable(self):
        out = Path(self.tmp.name) / "o.xlsx"
        export_xlsx(self.c, out)
        c2 = db.connect(":memory:"); db.migrate(c2)
        self.assertEqual(import_xlsx(c2, out)["people"], 3)
        c2.close()


class RealTrackerWording(unittest.TestCase):
    """Same status words and text-date style as the real tracker, with made-up people (no real data)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        src = Path(self.tmp.name) / "w.xlsx"
        wb = openpyxl.Workbook()
        ws = wb.active; ws.title = "Application Tracker"
        ws.append(["Instructions paragraph"]); ws.append([]); ws.append(HEADERS)
        rows = [  # (name, status, initial contact, follow-up, method)
            ("A Await", "Awaiting Response", "11/29/2026", None, "Email"),       # text date, only month-first works
            ("B Conn", "Connected", datetime(2026, 7, 24), datetime(2026, 7, 29), "LinkedIn"),
            ("C NotC", "Not Contacted", None, None, None),
            ("D Draft", "Draft Ready", None, None, "Email"),
            ("E Prog", "In Progress", None, "12/4/2026", "Application"),       # ambiguous: must be Dec 4
            ("F NotS", "Not Started", None, None, None),
            ("G Blank", None, datetime(2026, 8, 1), None, "Email"),           # blank status + date => sent
        ]
        for name, status, first, follow, method in rows:
            ws.append([name, "Example Org", None, None, None, None, first, method, status, follow,
                       None, None, None, None])
        wb.save(src)
        self.c = db.connect(":memory:"); db.migrate(self.c)
        self.r = import_xlsx(self.c, src)
        self.src = src

    def tearDown(self):
        self.c.close(); self.tmp.cleanup()

    def status(self, n):
        return self.c.execute("SELECT status FROM people WHERE name=?", (n,)).fetchone()[0]

    def test_all_status_words_recognized(self):
        self.assertFalse([w for w in self.r["warnings"] if "not recognized" in w])
        got = {n: self.status(n) for n in ("A Await", "B Conn", "C NotC", "D Draft", "E Prog", "F NotS")}
        self.assertEqual(got, {"A Await": "sent", "B Conn": "replied", "C NotC": "new",
                               "D Draft": "drafted", "E Prog": "drafted", "F NotS": "new"})

    def test_text_dates_are_month_first(self):
        a = self.c.execute("SELECT last_contacted FROM people WHERE name='A Await'").fetchone()[0]
        self.assertEqual(a, "2026-11-29")
        due = [r[0] for r in self.c.execute("SELECT due_at FROM follow_ups")]
        self.assertEqual(due, ["2026-12-04"])   # was wrongly 2026-04-12 when read day-first

    def test_export_keeps_original_wording(self):
        out = Path(self.tmp.name) / "o.xlsx"
        export_xlsx(self.c, out)
        rows = list(openpyxl.load_workbook(out)["Application Tracker"].iter_rows(values_only=True))
        words = {r[0]: r[8] for r in rows[3:] if r[0]}
        self.assertEqual(words["E Prog"], "In Progress")
        self.assertEqual(words["A Await"], "Awaiting Response")
        self.assertEqual({r[0]: r[7] for r in rows[3:] if r[0]}["E Prog"], "Application")  # extra column kept
        self.assertIsNone(words["G Blank"])            # blank stays blank, not "sent"
        follow = {r[0]: r[9] for r in rows[3:] if r[0]}
        self.assertEqual(follow["B Conn"].date(), date(2026, 7, 29))   # replied row keeps its sheet date
        self.assertEqual(follow["E Prog"].date(), date(2026, 12, 4))


if __name__ == "__main__":
    unittest.main()
