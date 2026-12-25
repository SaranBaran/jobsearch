"""Stage 6: drafters save every input, a posting copy and their output hash (so the Reviewer can
spot edits and a fixer can regenerate exactly)."""
import json
import unittest
from pathlib import Path

from jobsearch.agents import reviewer, tailor
from tests import test_coverletter as tc
from tests.test_coverletter import CV_JOB
from tests.test_outreach import OutreachBase


def record(path):
    return json.loads(Path(path).with_suffix(".facts.json").read_text(encoding="utf-8"))


class OutreachInputs(OutreachBase):
    def test_outreach_record_has_inputs_and_hash(self):
        r = self.run_draft(self.prof, why="Your mesh segmentation work is close to mine")
        rec = record(r.path)
        self.assertEqual(rec["made_hash"], reviewer.file_hash(r.path))
        self.assertEqual(rec["kind_file"], "draft")
        self.assertEqual(rec["inputs"]["why"], "Your mesh segmentation work is close to mine")
        self.assertEqual(rec["inputs"]["kind"], r.kind)

    def test_exclude_facts_respected(self):
        first = self.run_draft(self.prof, why="mesh segmentation")
        cred = [f for f in first.facts if not f.startswith(("profile-", "outreach-"))]
        self.assertTrue(cred)
        again = self.run_draft(self.prof, why="mesh segmentation", exclude_facts=[cred[0]])
        self.assertNotIn(cred[0], again.facts)

    def test_out_path_overwrites(self):
        first = self.run_draft(self.prof, why="mesh segmentation")
        again = self.run_draft(self.prof, why="geometry", out_path=first.path)
        self.assertEqual(again.path, first.path)
        self.assertEqual(len(list(self.out.glob("*.txt"))), 1)
        self.assertIn("geometry.", first.path.read_text(encoding="utf-8"))


class CoverBase(unittest.TestCase):
    # Borrow the cover-letter fixture without re-running its tests.
    setUp, tearDown, make = tc.Cover.setUp, tc.Cover.tearDown, tc.Cover.make


class CoverInputs(CoverBase):
    def test_cover_record_has_posting(self):
        posting = self.out.parent / "posting.txt"
        posting.write_text(CV_JOB)
        r = self.make(why="Your lab's mesh work is close to mine", posting_path=posting)
        rec = record(r.path)
        self.assertEqual(rec["posting"], str(posting))
        self.assertEqual(rec["kind_file"], "cover")
        self.assertEqual(rec["made_hash"], reviewer.file_hash(r.path))
        self.assertEqual(rec["inputs"]["org"], "Example Lab")
        self.assertEqual(rec["inputs"]["why"], "Your lab's mesh work is close to mine")

    def test_cover_exclude_facts(self):
        first = self.make()
        bullet = [f for f in first.facts if f.startswith("lab-") and f != "lab-role"][0]
        again = self.make(exclude_facts=[bullet])
        self.assertNotIn(bullet, again.facts)


class TailorInputs(CoverBase):
    def test_cv_record_has_hash_and_posting(self):
        base = tailor.load_plan(self.base)
        plan = tailor.select(base, CV_JOB, self.facts)
        for sec in plan.sections:                      # the fixture's pending fact is not for render
            for e in sec.entries:
                e.bullets = [b for b in e.bullets if b != "shop-2"]
        cv = self.out.parent / "cv.docx"
        tailor.fit(plan, cv, self.facts, counter=lambda ps: [1] * len(ps), posting="data/postings/x.txt")
        rec = record(cv)
        self.assertEqual(rec["made_hash"], reviewer.file_hash(cv))
        self.assertEqual(rec["kind_file"], "cv")
        self.assertEqual(rec["posting"], "data/postings/x.txt")
