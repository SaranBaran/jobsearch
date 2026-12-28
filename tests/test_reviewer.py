"""Stage 6 Reviewer: store, single-file review, suggestions."""
import tempfile
import unittest
from pathlib import Path

from jobsearch import db
from jobsearch.agents import reviewer


class StoreBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        self.conn = db.connect(":memory:")
        db.migrate(self.conn)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()


class StoreTests(StoreBase):
    def test_status_none_after_edit(self):
        f = self.d / "x.txt"
        f.write_text("hello")
        r = reviewer.Report(path=str(f), kind="draft", verdict="pass", blocking=[], suggestions=[],
                            accepted=[], file_hash=reviewer.file_hash(f))
        reviewer.save_report(self.conn, r)
        self.assertEqual(reviewer.current_status(self.conn, f), "pass")
        f.write_text("hello!")
        self.assertIsNone(reviewer.current_status(self.conn, f))

    def test_oks_tied_to_hash(self):
        f = self.d / "x.txt"
        f.write_text("hello")
        self.conn.execute("INSERT INTO review_oks (path, file_hash, item, note) VALUES (?,?,?,?)",
                          (str(f.resolve()), reviewer.file_hash(f), "2025", "from her lab page"))
        self.assertEqual(reviewer.oks_for(self.conn, f), {"2025"})
        f.write_text("hello!")
        self.assertEqual(reviewer.oks_for(self.conn, f), set())


# ---------------------------------------------------------------- single-file review (Task 3)

import json  # noqa: E402
from unittest import mock  # noqa: E402

import docx  # noqa: E402
import yaml  # noqa: E402

from jobsearch.agents import tailor  # noqa: E402
from tests import test_coverletter as tc  # noqa: E402
from tests.test_outreach import PROFILE, OutreachBase  # noqa: E402


def codes(report):
    return [i.code for i in report.blocking]


def append_line(path, line):
    path.write_text(path.read_text(encoding="utf-8").rstrip("\n") + "\n" + line + "\n", encoding="utf-8")


class DraftReview(OutreachBase):
    def setUp(self):
        super().setUp()
        prof = dict(PROFILE, never_say=["Examplish"])
        self.profile.write_text(yaml.safe_dump(prof, allow_unicode=True))

    def review(self, path, **kw):
        return reviewer.review(self.conn, path, check_pages=False, facts_path=self.facts,
                               profile_path=self.profile, **kw)

    def test_clean_draft_passes(self):
        r = self.run_draft(self.prof, why="Your mesh segmentation work is close to mine")
        rep = self.review(r.path)
        self.assertEqual((rep.verdict, codes(rep)), ("pass", []))

    def test_edited_numbers_need_you(self):
        r = self.run_draft(self.prof, why="Your mesh segmentation work is close to mine")
        append_line(r.path, "In 2019 I led 40 people.")
        rep = self.review(r.path)
        self.assertEqual({i.token for i in rep.blocking if i.code == "unknown_number"}, {"2019", "40"})
        self.assertEqual(rep.verdict, "needs_you")

    def test_typed_name_needs_you_then_ok(self):
        r = self.run_draft(self.prof, why="I read Dr. Chen's paper on mesh segmentation")
        rep = self.review(r.path)
        chen = [i for i in rep.blocking if i.token == "Chen"]
        self.assertEqual([i.code for i in chen], ["unknown_name"])
        self.assertFalse(chen[0].fixable)
        self.assertEqual(rep.verdict, "needs_you")
        self.conn.execute("INSERT INTO review_oks (path, file_hash, item, note) VALUES (?,?,?,?)",
                          (str(r.path.resolve()), reviewer.file_hash(r.path), "Chen", "her lab page"))
        rep = self.review(r.path)
        self.assertEqual(rep.verdict, "pass_with_ok")
        self.assertEqual([i.token for i in rep.accepted], ["Chen"])

    def test_never_say_in_draft(self):
        r = self.run_draft(self.prof, why="Your mesh segmentation work is close to mine")
        append_line(r.path, "I grew up watching Examplish cartoons.")
        self.assertIn("never_say", codes(self.review(r.path)))

    def test_recipient_mismatch(self):
        r = self.run_draft(self.prof, why="Your mesh segmentation work is close to mine")
        r.path.write_text(r.path.read_text(encoding="utf-8").replace("Hello Professor Lopez,", "Hello Professor Smith,"),
                          encoding="utf-8")
        self.assertIn("recipient_mismatch", codes(self.review(r.path)))

    def test_no_record_needs_you(self):                                         # RF1
        f = self.out / "hand-made.txt"
        self.out.mkdir(parents=True, exist_ok=True)
        f.write_text("Dear Ada,\nHello.\n")
        rep = self.review(f)
        self.assertEqual((rep.verdict, codes(rep)), ("needs_you", ["no_record"]))

    def test_sentence_start_words_not_names(self):                             # RF3
        r = self.run_draft(self.prof, why="Reading your paper, I saw mesh segmentation work close to mine")
        rep = self.review(r.path)
        self.assertNotIn("Reading", [i.token for i in rep.blocking])
        self.assertNotIn("I", [i.token for i in rep.blocking])


class CoverBase(unittest.TestCase):
    setUp, tearDown, make = tc.Cover.setUp, tc.Cover.tearDown, tc.Cover.make

    def posting(self, text):
        p = self.out.parent / "posting.txt"
        p.write_text(text)
        return p

    def review(self, path, **kw):
        kw.setdefault("check_pages", False)
        return reviewer.review(self.conn, path, facts_path=self.facts, base_path=self.base, **kw)

    def cv(self, job=tc.CV_JOB, posting=None):
        plan = tailor.select(tailor.load_plan(self.base), job, self.facts)
        for sec in plan.sections:
            for e in sec.entries:
                e.bullets = [b for b in e.bullets if b != "shop-2"]
        out = self.out.parent / "cv.docx"
        tailor.fit(plan, out, self.facts, counter=lambda ps: [1] * len(ps), posting=posting)
        return out


class CoverReview(CoverBase):
    def setUp(self):
        super().setUp()
        self.conn = db.connect(":memory:")
        db.migrate(self.conn)

    def test_clean_cover_passes(self):
        p = self.posting(tc.CV_JOB + " Join the Mesh Group at Example Lab.")
        r = self.make(why="I admire the Mesh Group", posting_path=p)
        rep = self.review(r.path)
        self.assertEqual((rep.verdict, codes(rep)), ("pass", []))

    def test_llm_why_not_typed(self):
        # An Auto-filled why names an org that is not in the posting: checked like app text -> not a pass.
        p = self.posting(tc.CV_JOB + " Join the Mesh Group at Example Lab.")
        r = self.make(why="I admire the Zorbex Group", why_source="llm", posting_path=p)
        rec = json.loads(r.path.with_suffix(".facts.json").read_text())
        self.assertEqual(rec["llm_why"], "I admire the Zorbex Group")
        self.assertNotIn("why", rec["typed"])
        rep = self.review(r.path)
        self.assertNotEqual(rep.verdict, "pass")
        z = [i for i in rep.blocking if i.token == "Zorbex"]
        self.assertTrue(z and z[0].fixable)         # app text: the fixer may change it (not her words)

    def test_typed_why_unchanged(self):
        # Same text typed by her: flagged as before, but marked as her words (not fixable by the app).
        p = self.posting(tc.CV_JOB + " Join the Mesh Group at Example Lab.")
        r = self.make(why="I admire the Zorbex Group", why_source="typed", posting_path=p)
        rep = self.review(r.path)
        z = [i for i in rep.blocking if i.token == "Zorbex"]
        self.assertTrue(z and not z[0].fixable)

    def test_number_only_in_posting_is_unknown(self):
        p = self.posting(tc.CV_JOB + " The lab has 12 robots.")
        r = self.make(why="Your lab has 12 robots", posting_path=p)
        self.assertIn("12", [i.token for i in self.review(r.path).blocking if i.code == "unknown_number"])

    def test_cover_without_posting_needs_you(self):
        r = self.make()
        rep = self.review(r.path)
        self.assertIn("posting_missing", codes(rep))
        self.assertEqual(rep.verdict, "needs_you")

    def test_never_say_not_checked_in_cover(self):
        p = self.posting(tc.CV_JOB)
        r = self.make(why="Your mesh work is close to mine", posting_path=p)
        rep = self.review(r.path, profile_path=self._profile(["mesh"]))
        self.assertNotIn("never_say", codes(rep))

    def _profile(self, words):
        f = self.out.parent / "outreach.yaml"
        f.write_text(yaml.safe_dump(dict(PROFILE, never_say=words)))
        return f

    def test_pages_unchecked_needs_you(self):                                   # RF4
        p = self.posting(tc.CV_JOB)
        r = self.make(why="Your mesh work is close to mine", posting_path=p)
        with mock.patch("jobsearch.agents.pagecheck.page_count", return_value=None):
            rep = self.review(r.path, check_pages=True)
        self.assertIn("pages_unchecked", codes(rep))
        self.assertEqual(rep.verdict, "needs_you")


class CvReview(CoverBase):
    def setUp(self):
        super().setUp()
        self.conn = db.connect(":memory:")
        db.migrate(self.conn)

    def test_real_cv_role_lines_pass(self):                                     # RF2
        cv = self.cv(posting=str(self.posting(tc.CV_JOB)))
        rep = self.review(cv)
        self.assertEqual((rep.verdict, codes(rep)), ("pass", []))

    def test_fact_changed(self):
        cv = self.cv(posting=str(self.posting(tc.CV_JOB)))
        d = docx.Document(str(cv))
        for p in d.paragraphs:
            for run in p.runs:
                if "Train segmentation models" in run.text:
                    run.text = run.text.replace("Train segmentation models", "Trained segmentation models")
        d.save(str(cv))
        rep = self.review(cv)
        self.assertIn("fact_changed", codes(rep))
        self.assertEqual(rep.verdict, "needs_you")

    def test_either_or_both(self):
        cv = self.cv(posting=str(self.posting(tc.CV_JOB)))
        recf = cv.with_suffix(".facts.json")
        rec = json.loads(recf.read_text())
        rec["facts"] += ["proj-role", "lab-side-db"]
        recf.write_text(json.dumps(rec))
        self.assertIn("either_or_both", codes(self.review(cv)))


# ---------------------------------------------------------------- suggestions (Task 6)

from jobsearch import llm  # noqa: E402


class Suggestions(unittest.TestCase):
    def test_parses_lines(self):
        out = reviewer.suggestions("Dear Ada, ...", "posting", "draft",
                                   chat=lambda msgs, **kw: "- Mention robotics\n- Shorter opening\n")
        self.assertEqual(out, ["Mention robotics", "Shorter opening"])

    def test_no_llm_no_suggestions(self):
        def down(msgs, **kw):
            raise llm.LLMUnavailable("no server")
        self.assertEqual(reviewer.suggestions("x", None, "draft", chat=down), [])


class SuggestionsNeverBlock(OutreachBase):
    def test_verdict_unchanged(self):
        r = self.run_draft(self.prof, why="Your mesh segmentation work is close to mine")
        with mock.patch.object(reviewer.llm, "chat", return_value="- Mention robotics"):
            rep = reviewer.review(self.conn, r.path, check_pages=False, suggest=True, facts_path=self.facts,
                                  profile_path=self.profile)
        self.assertEqual((rep.verdict, rep.suggestions), ("pass", ["Mention robotics"]))
