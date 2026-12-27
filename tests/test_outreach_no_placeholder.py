"""Drafts are ready to send even with no notes about the person (owner decision, 2026-12-27): no [WHY THEM] placeholder,
and a non-address in the email column (e.g. "LinkedIn (to find)" from the spreadsheet) is not used as an address."""
import unittest

from jobsearch import tracker
from jobsearch.agents import outreach, reviewer
from tests.test_outreach import OutreachBase


class NoWhyPlaceholder(OutreachBase):
    def test_role_line_when_no_why(self):
        p = tracker.upsert_person(self.conn, "Gaby Ives", self.lab, role="Head of Open Source Research",
                                  email="gaby@example.org")
        self.conn.commit()
        r = self.run_draft(p)
        t = self.text(r)
        self.assertNotIn("[WHY THEM", t)
        self.assertIn("I was interested to read about your role as Head of Open Source Research.", t)
        self.assertEqual(r.problems, [])

    def test_sentence_dropped_when_no_why_and_no_role(self):
        p = tracker.upsert_person(self.conn, "Nora Role", self.lab, email="nora@example.org")
        self.conn.commit()
        r = self.run_draft(p)
        t = self.text(r)
        self.assertNotIn("[WHY THEM", t)
        self.assertNotIn("  ", t.split("-" * 60)[1])          # no double space where the sentence was
        self.assertEqual(r.problems, [])

    def test_role_line_passes_reviewer(self):
        p = tracker.upsert_person(self.conn, "Gaby Ives", self.lab, role="Head of Open Source Research",
                                  email="gaby@example.org")
        self.conn.commit()
        r = self.run_draft(p)
        rep = reviewer.review(self.conn, r.path, check_pages=False, facts_path=self.facts, profile_path=self.profile)
        self.assertIn(rep.verdict, ("pass", "pass_with_ok"), rep.to_json())


class JunkEmailColumn(OutreachBase):
    def test_non_address_is_not_an_email(self):
        p = tracker.upsert_person(self.conn, "Gaby Ives", self.lab, role="Researcher", email="LinkedIn (to find)")
        self.conn.commit()
        rec = outreach.load_recipient(self.conn, p)
        self.assertEqual(rec.email, "")
        self.assertNotEqual(self.run_draft(p).channel, "email")

    def test_linkedin_url_in_email_column_becomes_profile(self):
        p = tracker.upsert_person(self.conn, "Shu Qi", self.lab, role="Researcher",
                                  email="https://www.linkedin.com/in/shu-qi/")
        self.conn.commit()
        rec = outreach.load_recipient(self.conn, p)
        self.assertEqual((rec.email, rec.profile_url), ("", "https://www.linkedin.com/in/shu-qi/"))

    def test_valid_email(self):
        self.assertTrue(outreach.valid_email("a.b+c@ex-ample.org"))
        self.assertFalse(outreach.valid_email("LinkedIn (to find)"))
        self.assertFalse(outreach.valid_email("https://slbooth.com/"))
        self.assertFalse(outreach.valid_email(""))


if __name__ == "__main__":
    unittest.main()
