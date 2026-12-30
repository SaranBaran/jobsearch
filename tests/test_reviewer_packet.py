"""Stage 6: packet checks (CV + cover letter for one job) and follow-up vs first email."""
import json
import unittest
from datetime import date
from pathlib import Path

import docx

from jobsearch import db, tracker
from jobsearch.agents import reviewer
from tests import test_coverletter as tc
from tests.test_outreach import OutreachBase
from tests.test_reviewer import CoverBase


def codes(reports):
    return {i.code for r in reports for i in r.blocking}


class Packet(CoverBase):
    def setUp(self):
        super().setUp()
        self.conn = db.connect(":memory:")
        db.migrate(self.conn)
        d = self.out.parent
        self.cvs, self.covers = d / "cvs", d / "covers"
        self.cvs.mkdir(); self.covers.mkdir()
        self.post = self.posting(tc.CV_JOB + " Example Lab is hiring.")

    def build(self, cv_job=tc.CV_JOB, org="Example Lab", cover_posting=None):
        cv = self.cv(job=cv_job, posting=str(self.post))
        cv.rename(self.cvs / "job.docx"); cv.with_suffix(".facts.json").rename(self.cvs / "job.facts.json")
        self.out = self.covers / "job.docx"
        self.make(org=org, why="Your mesh work is close to mine", posting_path=cover_posting or self.post)

    def run_packet(self):
        return reviewer.review_packet(self.conn, "job", check_pages=False, cvs_dir=self.cvs,
                                      covers_dir=self.covers, facts_path=self.facts, base_path=self.base)

    def test_clean_packet_passes(self):
        self.build()
        reps = self.run_packet()
        self.assertEqual([r.verdict for r in reps], ["pass", "pass"])
        self.assertEqual({r.packet for r in reps}, {"job"})

    def test_packet_missing(self):
        self.build()
        (self.covers / "job.docx").unlink()
        self.assertIn("packet_missing", codes(self.run_packet()))

    def test_packet_posting(self):
        other = self.posting(tc.CV_JOB + " Example Lab, other posting.")
        other = other.rename(other.with_name("other.txt"))
        self.build(cover_posting=other)
        self.assertIn("packet_posting", codes(self.run_packet()))

    def test_packet_org(self):
        self.build(org="Other Institute")
        self.assertIn("packet_org", codes(self.run_packet()))

    def test_confirmed_org_clears_only_the_org_warning(self):
        self.build(org="Other Institute")
        letter = self.covers / "job.docx"
        self.assertIsNone(reviewer.org_question(self.conn, letter))            # not reviewed yet: nothing to confirm
        with self.assertRaises(reviewer.ReviewError):
            reviewer.confirm_org(self.conn, letter)
        self.run_packet()
        self.assertEqual(reviewer.org_question(self.conn, letter), "Other Institute")
        reviewer.confirm_org(self.conn, letter)
        self.assertEqual([r.verdict for r in self.run_packet()], ["pass_with_ok"] * 2)
        self.assertIsNone(reviewer.org_question(self.conn, letter))
        (self.cvs / "job.docx").unlink()                                       # another problem still blocks
        self.assertIn("packet_missing", codes(self.run_packet()))

    def test_confirmed_org_is_asked_again_for_a_changed_letter(self):
        self.build(org="Other Institute")
        letter = self.covers / "job.docx"
        self.run_packet()
        reviewer.confirm_org(self.conn, letter)
        d = docx.Document(letter); d.add_paragraph("Edited."); d.save(letter)
        self.assertIn("packet_org", codes(self.run_packet()))

    def test_packet_either_or(self):
        self.build()
        recf = self.cvs / "job.facts.json"
        rec = json.loads(recf.read_text()); rec["facts"].append("proj-role"); recf.write_text(json.dumps(rec))
        recf = self.covers / "job.facts.json"
        rec = json.loads(recf.read_text()); rec["facts"].append("lab-side-db"); recf.write_text(json.dumps(rec))
        self.assertIn("packet_either_or", codes(self.run_packet()))


class FollowUp(OutreachBase):
    def review(self, path):
        return reviewer.review(self.conn, path, check_pages=False, facts_path=self.facts, profile_path=self.profile)

    def first_and_followup(self):
        first = self.run_draft(self.prof, why="Your mesh segmentation work is close to mine")
        tracker.record_event(self.conn, "sent", person_id=self.prof, at="2026-12-01")
        fu = self.run_draft(self.prof, kind="followup", today=date(2026, 12, 20))
        return first, fu

    def test_matching_followup_passes(self):
        _, fu = self.first_and_followup()
        self.assertNotIn("followup_mismatch", [i.code for i in self.review(fu.path).blocking])

    def test_followup_subject_mismatch(self):
        _, fu = self.first_and_followup()
        t = fu.path.read_text(encoding="utf-8")
        t = "\n".join(("Subject: Re: Something else" if ln.startswith("Subject: ") else ln) for ln in t.split("\n"))
        fu.path.write_text(t, encoding="utf-8")
        self.assertIn("followup_mismatch", [i.code for i in self.review(fu.path).blocking])
