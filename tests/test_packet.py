"""Task 4: one job's packet (CV + letter + review) with fake makers: no network, no soffice, no real DB."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from jobsearch import db, tracker
from jobsearch.agents import packet, tailor
from jobsearch.agents.scout_fetch import FetchError


def report(verdict, *msgs):
    return SimpleNamespace(verdict=verdict, blocking=[SimpleNamespace(message=m, where="") for m in msgs])


class PacketTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = db.connect(str(Path(self.tmp.name) / "t.db"))
        db.migrate(self.conn)
        self.calls = []
        self.reports = [report("pass"), report("pass_with_ok")]

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def opp(self, text="Posting text", url="https://example.org/j", lists="summer", laidlaw=0):
        org = tracker.get_or_create_org(self.conn, "Lab X / ETH")
        oid = tracker.add_opportunity(self.conn, org, "Research Intern, Vision", url=url, posting_text=text,
                                      lists=lists)
        self.conn.execute("UPDATE opportunities SET laidlaw = ? WHERE id = ?", (laidlaw, oid))
        self.conn.commit()
        return oid

    def makers(self, cv_error=None):
        def cv(**kw):
            self.calls.append(("cv", kw))
            if cv_error:
                raise cv_error
            return Path("cv.docx")

        def cover(**kw):
            self.calls.append(("cover", kw))
            return Path("cover.docx")

        return {"cv": cv, "cover": cover, "review": lambda **kw: self.reports}

    def run_make(self, oid, **kw):
        return packet.make(self.conn, oid, why=None, why_source=None, makers=kw.pop("makers", self.makers()), **kw)

    def test_packet_name(self):
        self.assertEqual(packet.packet_name("Lab X / ETH", "Research Intern, Vision", 42),
                         "lab-x-eth-research-intern-vision-42")
        self.assertLessEqual(len(packet.packet_name("a" * 50, "b" * 50, 7)), 60 + len("-7"))

    def test_review_asks_no_model_for_notes(self):
        """The Today page never shows the model's quality notes, and they cost minutes of model time per job."""
        with mock.patch.object(packet.reviewer_fix, "safe_loop", return_value=report("pass")) as loop, \
                mock.patch.object(packet.reviewer, "review_packet", return_value=[]):
            packet._review(conn=self.conn, name="n", cv="cv.docx", cover="cover.docx")
        self.assertEqual([c.kwargs.get("suggest") for c in loop.call_args_list], [False, False])

    def test_all_pass_is_pass(self):
        r = self.run_make(self.opp())
        self.assertEqual((r.verdict, r.problems), ("pass", []))
        self.assertEqual((r.cv, r.cover), (Path("cv.docx"), Path("cover.docx")))

    def test_a_changed_why_makes_only_the_letter_again_and_a_failure_puts_the_old_one_back(self):
        dirs = [Path(self.tmp.name) / d for d in ("cvs", "covers")]
        oid = self.opp()
        name = packet.packet_name("Lab X / ETH", "Research Intern, Vision", oid)
        for d in dirs:
            d.mkdir()
            (d / f"{name}.docx").write_text("old")
        letter = dirs[1] / f"{name}.docx"

        def broken(**kw):
            letter.write_text("half new")
            raise tailor.TailorError("A fact is gone.")
        with mock.patch.object(packet, "out_dirs", lambda: tuple(dirs)):
            r = self.run_make(oid, keep_cv=True)
            self.assertEqual(([c[0] for c in self.calls], r.cv), (["cover"], dirs[0] / f"{name}.docx"))
            r = self.run_make(oid, keep_cv=True, makers={**self.makers(), "cover": broken})
        self.assertEqual((r.verdict, letter.read_text()), ("failed", "old"))

    def test_the_letter_uses_the_corrected_company_name_and_the_files_keep_theirs(self):
        oid = self.opp()
        before = self.run_make(oid).name
        self.conn.execute("UPDATE organizations SET letter_name = 'Lab X'")
        r = self.run_make(oid)
        self.assertEqual(([c[1]["org"] for c in self.calls if c[0] == "cover"], r.name), (["Lab X / ETH", "Lab X"], before))

    def test_one_needs_you_is_needs_you(self):
        self.reports = [report("pass"), report("needs_you", "Unknown number 40%", "Name not in facts")]
        r = self.run_make(self.opp())
        self.assertEqual(r.verdict, "needs_you")
        self.assertEqual(r.problems, ["Unknown number 40%", "Name not in facts"])

    def test_cv_error_is_failed(self):
        r = self.run_make(self.opp(), makers=self.makers(cv_error=tailor.TailorError("No fact fits\nTraceback...")))
        self.assertEqual(r.verdict, "failed")
        self.assertEqual(r.problems, ["No fact fits."])
        self.assertIsNone(r.cv)

    def test_unexpected_error_is_failed(self):
        r = self.run_make(self.opp(), makers=self.makers(cv_error=OSError("disk full /secret/path")))
        self.assertEqual(r.verdict, "failed")
        self.assertEqual(len(r.problems), 1)
        self.assertIn("OSError", r.problems[0])
        self.assertNotIn("secret", r.problems[0])

    def test_cv_too_long_is_needs_you_and_still_reviews(self):
        e = packet.CVTooLong(Path("cv.docx"), 2, Path("cv.plan.yaml"))
        r = self.run_make(self.opp(), makers=self.makers(cv_error=e))
        self.assertEqual((r.verdict, r.cv, r.cover), ("needs_you", Path("cv.docx"), Path("cover.docx")))
        self.assertEqual(r.problems, ["CV is 2 pages: edit the plan (cv.plan.yaml) and remake."])
        self.assertEqual([c[0] for c in self.calls], ["cv", "cover"])

    def test_no_reports_is_needs_you(self):
        self.reports = []
        r = self.run_make(self.opp())
        self.assertEqual((r.verdict, r.problems), ("needs_you", ["Not reviewed."]))

    def test_fetches_missing_text_once(self):
        oid = self.opp(text="")
        got = []

        class F:
            pass

        import jobsearch.agents.scout_sources as ss
        orig = ss.fetch_posting
        ss.fetch_posting = lambda url, fetcher: got.append(url) or SimpleNamespace(text="Fetched body")
        try:
            r = self.run_make(oid, fetcher=F())
        finally:
            ss.fetch_posting = orig
        self.assertEqual(r.verdict, "pass")
        self.assertEqual(got, ["https://example.org/j"])
        self.assertEqual(self.conn.execute("SELECT posting_text FROM opportunities WHERE id=?", (oid,)).fetchone()[0],
                         "Fetched body")
        self.assertEqual(self.calls[0][1]["job_text"], "Fetched body")

    def test_fetch_failure_is_failed(self):
        oid = self.opp(text="")
        import jobsearch.agents.scout_sources as ss
        orig = ss.fetch_posting

        def boom(url, fetcher):
            raise FetchError("404")
        ss.fetch_posting = boom
        try:
            r = self.run_make(oid, fetcher=object())
        finally:
            ss.fetch_posting = orig
        self.assertEqual(r.verdict, "failed")
        self.assertIn("couldn't get the posting text", r.problems[0])
        self.assertEqual(self.calls, [])

    def test_laidlaw_passed(self):
        self.run_make(self.opp(laidlaw=1))
        self.assertIs(self.calls[1][1]["laidlaw"], True)

    def test_laidlaw_ignored_on_long(self):
        self.run_make(self.opp(laidlaw=1, lists="long"))
        self.assertIs(self.calls[1][1]["laidlaw"], False)


if __name__ == "__main__":
    unittest.main()
