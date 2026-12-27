"""Message style for applied jobs and the Laidlaw switch (item C, task 3). Made-up facts and people."""
import json
import unittest
from datetime import date

from jobsearch import db, tracker
from jobsearch.agents import coverletter, outreach, reviewer
from tests import test_coverletter as tc
from tests.test_outreach import TODAY, OutreachBase

LAIDLAW = "As a Laidlaw Scholar, I have funding for a summer research project."
TITLE = "Vision Research Intern"


class Applied(OutreachBase):
    def setUp(self):
        super().setUp()
        self.lead = tracker.upsert_person(self.conn, "Lee Chen", self.lab, role="Head of Vision Group",
                                          email="lee@example.org")
        self.conn.commit()

    def test_applied_lead_template_mentions_title_and_no_hiring_ask(self):
        r = self.run_draft(self.lead, applied_for=TITLE, why="Your group's mesh segmentation work is close to mine")
        self.assertEqual(r.kind, "applied-lead")
        t = self.text(r)
        self.assertIn(TITLE, t)
        self.assertIn("I recently applied for the Vision Research Intern position", t)
        self.assertIn("look at my application", t)
        self.assertNotIn("are you hiring", t.lower())
        self.assertEqual(r.problems, [])
        self.assertIn("As a Research Assistant at Example Vision Lab", t)       # fit line from an approved fact

    def test_applied_lead_on_linkedin(self):
        li = tracker.upsert_person(self.conn, "Lia Fox", self.lab, role="Lab Director",
                                   profile_url="https://www.linkedin.com/in/lia")
        self.conn.commit()
        r = self.run_draft(li, applied_for=TITLE, why="Your work on meshes is close to mine")
        self.assertEqual((r.kind, r.channel), ("applied-lead", "linkedin"))
        self.assertIn(TITLE, self.text(r))
        self.assertNotIn("Subject:", self.text(r))

    def test_alum_applied_line_no_application_request(self):
        r = self.run_draft(self.alum, applied_for=TITLE, why="Your work on archives caught my eye")
        self.assertEqual(r.kind, "informational")
        t = self.text(r)
        self.assertIn("I recently applied for the Vision Research Intern position.", t)
        for bad in ("referral", "look at my application", "my application"):
            self.assertNotIn(bad, t.lower())
        self.assertEqual(r.problems, [])

    def test_staff_non_lead_gets_informational(self):
        r = self.run_draft(self.li, applied_for=TITLE, why="I follow your investigations")
        self.assertEqual(r.kind, "informational")
        self.assertIn("I recently applied for", self.text(r))

    def test_without_applied_for_nothing_changes(self):
        r = self.run_draft(self.alum, why="Your work on archives caught my eye")
        self.assertNotIn("applied", self.text(r))

    def test_applied_draft_cites_title_and_review_passes(self):
        r = self.run_draft(self.lead, applied_for=TITLE, why="Your group's mesh segmentation work is close to mine")
        rec = json.loads(r.path.with_suffix(".facts.json").read_text())
        self.assertEqual(rec["applied_for"], TITLE)
        self.assertEqual(rec["inputs"]["applied_for"], TITLE)
        rep = reviewer.review(self.conn, r.path, check_pages=False, facts_path=self.facts, profile_path=self.profile)
        self.assertEqual(rep.verdict, "pass", [i.message for i in rep.blocking])


class LaidlawSwitch(OutreachBase):
    def test_laidlaw_false_omits_funding_sentence_keeps_subject(self):
        for who in (self.prof, self.alum):
            r = self.run_draft(who, laidlaw=False, applied_for=TITLE, why="Your work is close to mine")
            t = self.text(r)
            self.assertNotIn(LAIDLAW, t)
            self.assertNotIn("outreach-laidlaw", json.loads(r.path.with_suffix(".facts.json").read_text())["facts"])
            self.assertEqual(r.problems, [])
        r = self.run_draft(self.prof, laidlaw=False, why="Your work is close to mine", today=date(2026, 12, 24))
        self.assertIn("Subject: Summer 2027 Internship Inquiry – Laidlaw Scholar at Brown University", self.text(r))
        self.assertNotIn(LAIDLAW, self.text(r))

    def test_laidlaw_true_includes_sentence(self):
        r = self.run_draft(self.prof, laidlaw=True, why="Your work is close to mine")
        self.assertIn(LAIDLAW, self.text(r))
        self.assertIn("outreach-laidlaw", json.loads(r.path.with_suffix(".facts.json").read_text())["facts"])

    def test_laidlaw_true_in_applied_lead(self):
        lead = tracker.upsert_person(self.conn, "Lee Chen", self.lab, role="Head of Vision Group", email="l@example.org")
        r = self.run_draft(lead, laidlaw=True, applied_for=TITLE, why="Your work is close to mine")
        self.assertEqual(r.kind, "applied-lead")
        self.assertIn(LAIDLAW, self.text(r))

    def test_laidlaw_none_follows_summer_list_of_the_org(self):
        r = self.run_draft(self.prof, why="Your work is close to mine")           # no opportunity at the lab
        self.assertNotIn(LAIDLAW, self.text(r))
        o = tracker.add_opportunity(self.conn, self.lab, "Long Role")
        self.conn.execute("UPDATE opportunities SET lists = 'long' WHERE id = ?", (o,))
        self.conn.commit()
        r = self.run_draft(self.prof, why="Your work is close to mine", today=date(2026, 12, 24))
        self.assertNotIn(LAIDLAW, self.text(r))
        o = tracker.add_opportunity(self.conn, self.lab, "Summer Role")
        self.conn.execute("UPDATE opportunities SET lists = 'summer,long' WHERE id = ?", (o,))
        self.conn.commit()
        r = self.run_draft(self.prof, why="Your work is close to mine", today=date(2026, 12, 25))
        self.assertIn(LAIDLAW, self.text(r))
        self.conn.execute("UPDATE opportunities SET screen = 'skip' WHERE id = ?", (o,))
        self.conn.commit()
        r = self.run_draft(self.prof, why="Your work is close to mine", today=date(2026, 12, 26))
        self.assertNotIn(LAIDLAW, self.text(r))


class LaidlawInApplied(OutreachBase):
    """Spec goal 5: a ticked summer job's Dive Deeper message carries the Laidlaw line, whoever gets it."""

    def facts_of(self, r):
        return json.loads(r.path.with_suffix(".facts.json").read_text())["facts"]

    def test_informational_email_with_applied_for(self):
        r = self.run_draft(self.alum, laidlaw=True, applied_for=TITLE, why="Your work on archives caught my eye")
        self.assertEqual((r.kind, r.channel), ("informational", "email"))
        self.assertIn(LAIDLAW, self.text(r))
        self.assertIn("outreach-laidlaw", self.facts_of(r))
        self.assertEqual(r.problems, [])

    def test_informational_linkedin_with_applied_for(self):
        r = self.run_draft(self.li, laidlaw=True, applied_for=TITLE, why="I follow your investigations")
        self.assertEqual((r.kind, r.channel), ("informational", "linkedin"))
        self.assertIn(LAIDLAW, self.text(r))
        self.assertIn("outreach-laidlaw", self.facts_of(r))

    def test_applied_lead_linkedin(self):
        li = tracker.upsert_person(self.conn, "Lia Fox", self.lab, role="Lab Director",
                                   profile_url="https://www.linkedin.com/in/lia")
        self.conn.commit()
        r = self.run_draft(li, laidlaw=True, applied_for=TITLE, why="Your work on meshes is close to mine")
        self.assertEqual((r.kind, r.channel), ("applied-lead", "linkedin"))
        self.assertIn(LAIDLAW, self.text(r))
        self.assertIn("outreach-laidlaw", self.facts_of(r))

    def test_informational_without_applied_for_has_no_laidlaw(self):
        for who in (self.alum, self.li):
            r = self.run_draft(who, laidlaw=True, why="Your work caught my eye")
            self.assertEqual(r.kind, "informational")
            self.assertNotIn(LAIDLAW, self.text(r))
            self.assertNotIn("outreach-laidlaw", self.facts_of(r))

    def test_informational_laidlaw_draft_passes_reviewer(self):
        r = self.run_draft(self.alum, laidlaw=True, applied_for=TITLE, why="Your work on archives caught my eye")
        rep = reviewer.review(self.conn, r.path, check_pages=False, facts_path=self.facts, profile_path=self.profile)
        self.assertEqual(rep.verdict, "pass", [i.message for i in rep.blocking])


class CoverCliLaidlaw(unittest.TestCase):
    """cli._cover: with --opp, the job's Laidlaw tick (summer list only) reaches coverletter.make."""

    def setUp(self):
        import tempfile
        from pathlib import Path
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.job = Path(self.tmp.name) / "job.txt"
        self.job.write_text("A job.", encoding="utf-8")
        self.conn = db.connect(":memory:")
        db.migrate(self.conn)
        self.addCleanup(self.conn.close)
        self.org = tracker.get_or_create_org(self.conn, "Lab X")
        self.conn.commit()

    def run_cover(self, opp):
        import argparse
        from unittest import mock
        from jobsearch import cli
        a = argparse.Namespace(name="x", job=str(self.job), org="Lab X", position="Intern position", why=None,
                               to=None, salutation=None, role=None, relate=None, opp=opp)
        letter = mock.Mock(path="x.docx", pages=1, facts=[], warnings=[], problems=[])
        with mock.patch.object(coverletter, "make", return_value=letter) as mk, \
                mock.patch.object(cli, "_save_posting", return_value="p.txt"), \
                mock.patch.object(cli, "_auto_review"):
            self.assertEqual(cli._cover(self.conn, a), 0)
        return mk.call_args.kwargs

    def opp(self, laidlaw, lists):
        o = tracker.add_opportunity(self.conn, self.org, TITLE)
        self.conn.execute("UPDATE opportunities SET laidlaw = ?, lists = ? WHERE id = ?", (laidlaw, lists, o))
        self.conn.commit()
        return o

    def test_ticked_summer_job_adds_laidlaw(self):
        self.assertIs(self.run_cover(self.opp(1, "summer,long"))["laidlaw"], True)

    def test_ticked_long_only_job_no_laidlaw(self):
        self.assertIs(self.run_cover(self.opp(1, "long"))["laidlaw"], False)

    def test_unticked_summer_job_no_laidlaw(self):
        self.assertIs(self.run_cover(self.opp(0, "summer"))["laidlaw"], False)

    def test_no_opp_no_laidlaw(self):
        self.assertIs(self.run_cover(None)["laidlaw"], False)

    def test_cover_make_accepts_opp_flag(self):
        from unittest import mock
        from pathlib import Path
        from jobsearch import cli
        seen = []
        with mock.patch.object(cli, "_cover", side_effect=lambda conn, a: seen.append(a.opp) or 0):
            cli.main(["--db", str(Path(self.tmp.name) / "t.db"), "cover", "make", "x", "--job", "j.txt",
                      "--org", "O", "--position", "P", "--opp", "7"])
        self.assertEqual(seen, [7])


class CoverLaidlaw(tc.Cover):
    def setUp(self):
        super().setUp()
        self.facts.write_text(tc.FACTS + "  - {id: outreach-laidlaw, text: \"" + LAIDLAW
                              + "\", source: s, allowed_uses: [outreach], status: approved}\n", encoding="utf-8")
        self.conn = db.connect(":memory:")
        db.migrate(self.conn)
        self.addCleanup(self.conn.close)

    def test_cover_letter_laidlaw_line_passes_reviewer(self):
        posting = self.out.parent / "posting.txt"
        posting.write_text(tc.CV_JOB)
        r = self.make(why="Your lab's mesh work is close to mine", laidlaw=True, posting_path=posting)
        self.assertIn(LAIDLAW, " ".join(self.texts()))
        self.assertIn("outreach-laidlaw", r.facts)
        rec = json.loads(self.out.with_suffix(".facts.json").read_text())
        self.assertTrue(rec["inputs"]["laidlaw"])
        rep = reviewer.review(self.conn, self.out, check_pages=False, facts_path=self.facts, base_path=self.base)
        self.assertEqual((rep.verdict, [i.message for i in rep.blocking]), ("pass", []))

    def test_other_outreach_only_fact_cited_by_a_letter_is_still_flagged(self):
        import docx
        self.facts.write_text(self.facts.read_text(encoding="utf-8")
                              + "  - {id: outreach-other, text: Zorblax Institute gave me a prize., source: s,"
                                " allowed_uses: [outreach], status: approved}\n", encoding="utf-8")
        posting = self.out.parent / "posting.txt"
        posting.write_text(tc.CV_JOB)
        self.make(why="Your lab's mesh work is close to mine", posting_path=posting)
        d = docx.Document(str(self.out))
        d.paragraphs[5].add_run(" Zorblax Institute gave me a prize.")
        d.save(str(self.out))
        rec_path = self.out.with_suffix(".facts.json")
        rec = json.loads(rec_path.read_text())
        rec["facts"].append("outreach-other")
        rec_path.write_text(json.dumps(rec))
        rep = reviewer.review(self.conn, self.out, check_pages=False, facts_path=self.facts, base_path=self.base)
        self.assertIn("Zorblax", [i.token for i in rep.blocking])

    def test_cover_letter_default_has_no_laidlaw(self):
        r = self.make(why="x")
        self.assertNotIn("Laidlaw", " ".join(self.texts()))
        self.assertNotIn("outreach-laidlaw", r.facts)

    def test_laidlaw_without_approved_fact_is_an_error(self):
        self.facts.write_text(tc.FACTS, encoding="utf-8")
        with self.assertRaises(coverletter.CoverError):
            self.make(why="x", laidlaw=True)


class DivePickWiring(OutreachBase):
    """people._draft_pick hands the pick's job and Laidlaw flag to the drafter."""

    def _pick(self, purpose, opp_laidlaw, lists):
        from unittest import mock
        from jobsearch.agents import people
        o = tracker.add_opportunity(self.conn, self.lab, TITLE)
        self.conn.execute("UPDATE opportunities SET laidlaw = ?, lists = ? WHERE id = ?", (opp_laidlaw, lists, o))
        cur = self.conn.execute("""INSERT INTO daily_picks (date, slot, kind, person_id, org_id, purpose, opportunity_id)
                                   VALUES ('2026-12-23', 100, 'person', ?, ?, ?, ?)""",
                                (self.prof, self.lab, purpose, o if purpose == "dive" else None))
        self.conn.commit()
        person = self.conn.execute("SELECT * FROM people WHERE id = ?", (self.prof,)).fetchone()
        res = mock.Mock(blocked=[], path=self.out / "x.txt")
        with mock.patch.object(outreach, "draft", return_value=res) as d, \
                mock.patch("jobsearch.agents.reviewer_fix.safe_loop"):
            people._draft_pick(self.conn, cur.lastrowid, person, {}, {"profile_path": self.profile}, TODAY)
        return d.call_args.kwargs

    def test_dive_pick_passes_title_and_laidlaw(self):
        kw = self._pick("dive", 1, "summer,long")
        self.assertEqual((kw["applied_for"], kw["laidlaw"]), (TITLE, True))

    def test_dive_pick_long_job_never_laidlaw(self):
        kw = self._pick("dive", 1, "long")
        self.assertEqual((kw["applied_for"], kw["laidlaw"]), (TITLE, False))

    def test_daily_pick_leaves_both_unset(self):
        kw = self._pick("daily", 1, "summer")
        self.assertEqual((kw["applied_for"], kw["laidlaw"]), (None, None))


if __name__ == "__main__":
    unittest.main()
