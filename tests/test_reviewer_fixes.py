"""Fixes from the stage 6 final review: each test reproduces one finding."""
import json
from datetime import date
from unittest import mock

import yaml

from jobsearch.agents import reviewer, reviewer_fix
from tests import test_coverletter as tc
from tests.test_outreach import PROFILE, OutreachBase
from tests.test_people_today import CFG, DAY1, TodayBase
from tests.test_reviewer_packet import Packet


def append_line(path, line):
    path.write_text(path.read_text(encoding="utf-8").rstrip("\n") + "\n" + line + "\n", encoding="utf-8")


class F1AcceptOnlyTruthItems(OutreachBase):
    def setUp(self):
        super().setUp()
        self.profile.write_text(yaml.safe_dump(dict(PROFILE, never_say=["Examplish"]), allow_unicode=True))

    def src(self):
        return {"facts_path": self.facts, "profile_path": self.profile, "check_pages": False}

    def test_ok_on_name_does_not_clear_never_say(self):
        r = self.run_draft(self.prof, why="Your mesh segmentation work is close to mine")
        append_line(r.path, "I love Examplish films.")
        rep = reviewer.review(self.conn, r.path, **self.src())
        rid = reviewer.save_report(self.conn, rep)
        rep = reviewer_fix.accept(self.conn, rid, "Examplish", "true", **self.src())
        self.assertIn("never_say", [i.code for i in rep.blocking])
        self.assertEqual(rep.verdict, "needs_you")

    def test_accept_refuses_placeholder(self):
        r = self.run_draft(self.prof)
        # Drafts no longer leave a [WHY THEM] gap; put one in by hand (as an edited draft could have).
        t = r.path.read_text(encoding="utf-8")
        r.path.write_text(t.replace("My name is", "[WHY THEM: fill this] My name is", 1), encoding="utf-8")
        rep = reviewer.review(self.conn, r.path, **self.src())
        ph = [i for i in rep.blocking if i.code == "placeholder"][0]
        ph.fixable = False
        rid = reviewer.save_report(self.conn, rep)
        with self.assertRaises(reviewer.ReviewError):
            reviewer_fix.accept(self.conn, rid, ph.token, "x", **self.src())


class F2NeverSayUnchecked(OutreachBase):
    def test_missing_profile_blocks(self):
        r = self.run_draft(self.prof, why="Your mesh segmentation work is close to mine")
        rep = reviewer.review(self.conn, r.path, check_pages=False, facts_path=self.facts,
                              profile_path=self.profile.parent / "missing.yaml")
        self.assertIn("never_say_unchecked", [i.code for i in rep.blocking])
        self.assertEqual(rep.verdict, "needs_you")


class F3ReviewNeverCrashesDailyList(TodayBase):
    def test_today_survives_review_error(self):
        with mock.patch.object(reviewer_fix, "run_loop", side_effect=RuntimeError("boom")):
            rows = self.today()
        people_rows = [r for r in rows if r["kind"] == "person"]
        self.assertEqual(len(people_rows), 5)
        st = reviewer.current_status(self.conn, people_rows[0]["draft_path"])
        self.assertEqual(st, "needs_you")


class F4PacketVerdictSticks(Packet):
    def test_single_review_does_not_hide_packet_problem(self):
        self.build(org="Other Institute")
        self.run_packet()
        cover = self.covers / "job.docx"
        rep = reviewer.review(self.conn, cover, check_pages=False, facts_path=self.facts, base_path=self.base)
        reviewer.save_report(self.conn, rep)
        self.assertEqual(rep.verdict, "pass")
        self.assertEqual(reviewer.current_status(self.conn, cover), "needs_you")


class F5PostingByContent(Packet):
    def test_same_posting_text_in_two_files_is_same_posting(self):
        copy = self.post.with_name("copy.txt")
        copy.write_text(self.post.read_text())
        self.build(cover_posting=copy)
        self.assertNotIn("packet_posting", {i.code for r in self.run_packet() for i in r.blocking})

    def test_save_posting_never_overwrites(self):
        from jobsearch import cli
        from jobsearch.config import settings
        d = self.out.parent
        a, b = d / "a.txt", d / "b.txt"
        a.write_text("job one"); b.write_text("job two")
        with mock.patch.dict(settings["scout"], {"postings_dir": str(d / "postings")}):
            pa, pb = cli._save_posting(str(a), "x"), cli._save_posting(str(b), "x")
        self.assertNotEqual(pa, pb)


class F6FixerRedraft(OutreachBase):
    def setUp(self):
        super().setUp()
        self.profile.write_text(yaml.safe_dump(dict(PROFILE, never_say=["UN"]), allow_unicode=True))

    def test_fix_round_logs_no_event_and_keeps_day(self):
        r = self.run_draft(self.prof, why="I want to work on human rights archives")
        n = self.conn.execute("SELECT count(*) FROM events WHERE type='drafted'").fetchone()[0]
        reviewer_fix.run_loop(self.conn, r.path, check_pages=False, suggest=False,
                              facts_path=self.facts, profile_path=self.profile)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM events WHERE type='drafted'").fetchone()[0], n)
        self.assertTrue(r.path.exists())
        self.assertEqual(json.loads(r.path.with_suffix(".facts.json").read_text())["made_on"], "2026-12-23")

    def test_blocked_redraft_is_not_a_fix(self):
        r = self.run_draft(self.prof, why="I want to work on human rights archives")
        rep = reviewer.review(self.conn, r.path, check_pages=False, facts_path=self.facts, profile_path=self.profile)
        from jobsearch.agents import outreach
        with mock.patch.object(outreach, "draft", return_value=outreach.Draft(blocked=["paced"])):
            self.assertFalse(reviewer_fix.fix(self.conn, r.path, rep, facts_path=self.facts,
                                              profile_path=self.profile))
