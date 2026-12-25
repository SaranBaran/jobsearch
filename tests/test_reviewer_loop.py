"""Stage 6: the fix loop (max 3 rounds) and your OK for true items."""
from unittest import mock

import yaml

from jobsearch.agents import reviewer, reviewer_fix
from tests.test_outreach import PROFILE, OutreachBase


class Loop(OutreachBase):
    def setUp(self):
        super().setUp()
        # "UN" is in the approved fact archive-1, so a draft citing it breaks the never-say rule.
        self.profile.write_text(yaml.safe_dump(dict(PROFILE, never_say=["UN"]), allow_unicode=True))

    def src(self):
        return {"facts_path": self.facts, "profile_path": self.profile}

    def loop(self, path):
        return reviewer_fix.run_loop(self.conn, path, check_pages=False, suggest=False, **self.src())

    def rounds(self, path):
        return [r["verdict"] for r in self.conn.execute("SELECT verdict FROM reviews WHERE path=? ORDER BY id",
                                                        (str(path.resolve()),))]

    def test_fixer_drops_offending_fact(self):
        r = self.run_draft(self.prof, why="I want to work on human rights archives")
        self.assertIn("archive-1", r.facts)
        rep = self.loop(r.path)
        self.assertEqual(rep.verdict, "pass")
        self.assertEqual(rep.round, 2)
        self.assertEqual(self.rounds(r.path), ["fail", "pass"])
        self.assertNotIn("UN human rights", r.path.read_text(encoding="utf-8"))

    def test_gives_up_after_three_rounds(self):
        r = self.run_draft(self.prof, why="I want to work on human rights archives")
        with mock.patch.object(reviewer_fix, "fix", return_value=True):
            rep = self.loop(r.path)
        self.assertEqual((rep.verdict, rep.round), ("needs_you", 3))
        self.assertEqual(len(self.rounds(r.path)), 3)

    def test_nothing_to_fix_is_one_round(self):
        r = self.run_draft(self.prof, why="I want to work on human rights archives")
        with mock.patch.object(reviewer_fix, "fix", return_value=False):
            rep = self.loop(r.path)
        self.assertEqual((rep.verdict, rep.round), ("needs_you", 1))
        self.assertEqual(self.rounds(r.path), ["needs_you"])

    def test_edited_file_never_fixed(self):
        r = self.run_draft(self.prof, why="I want to work on human rights archives")
        r.path.write_text(r.path.read_text(encoding="utf-8") + "\nP.S. hello\n", encoding="utf-8")
        with mock.patch.object(reviewer_fix, "fix") as fx:
            rep = self.loop(r.path)
        fx.assert_not_called()
        self.assertEqual((rep.verdict, rep.round), ("needs_you", 1))


class Accept(OutreachBase):
    def src(self):
        return {"facts_path": self.facts, "profile_path": self.profile}

    def test_accept_typed_name(self):
        r = self.run_draft(self.prof, why="I read Dr. Chen's paper on mesh segmentation")
        rep = reviewer_fix.run_loop(self.conn, r.path, check_pages=False, suggest=False, **self.src())
        self.assertEqual(rep.verdict, "needs_you")
        rid = self.conn.execute("SELECT max(id) FROM reviews").fetchone()[0]
        rep = reviewer_fix.accept(self.conn, rid, "Chen", "her lab page", **self.src())
        self.assertEqual(rep.verdict, "pass_with_ok")
        self.assertEqual(reviewer.current_status(self.conn, r.path), "pass_with_ok")

    def test_accept_refuses_fixable_item(self):
        r = self.run_draft(self.prof, why="I read Dr. Chen's paper on mesh segmentation")
        rep = reviewer.review(self.conn, r.path, check_pages=False, **self.src())
        rep.blocking.append(reviewer.Item("never_say", "x", token="UN", fixable=True))
        rid = reviewer.save_report(self.conn, rep)
        with self.assertRaises(reviewer.ReviewError):
            reviewer_fix.accept(self.conn, rid, "UN", "no", **self.src())

    def test_accept_after_file_deleted(self):                                   # RF5
        r = self.run_draft(self.prof, why="I read Dr. Chen's paper on mesh segmentation")
        reviewer_fix.run_loop(self.conn, r.path, check_pages=False, suggest=False, **self.src())
        rid = self.conn.execute("SELECT max(id) FROM reviews").fetchone()[0]
        r.path.unlink()
        with self.assertRaisesRegex(reviewer.ReviewError, "file not found"):
            reviewer_fix.accept(self.conn, rid, "Chen", "x", **self.src())
