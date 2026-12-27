"""Applied + Dive Deeper (item C): mark applied, pick one person at a job's org, no invented people."""
import json
import unittest
from datetime import date, timedelta
from unittest import mock

from jobsearch import db, tracker
from jobsearch.agents import chain, people
from tests.test_people_score import CFG

DAY = date(2027, 1, 4)
DCFG = {**CFG, "warm": {**CFG["warm"], "brown": {"weight": 1.0, "keywords": ["Brown University"],
                                                  "countries": [], "manual_only": False}}}


class DiveBase(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        db.migrate(self.conn)
        self.org = tracker.get_or_create_org(self.conn, "Lab X", in_tracker=0, hires_international="yes")
        self.opp = tracker.add_opportunity(self.conn, self.org, "Vision Research Intern", notes="perception robotics")
        people.mark_applied(self.conn, self.opp, DAY - timedelta(days=1))   # Dive Deeper is for applied jobs only
        patcher = mock.patch.object(people, "_draft_pick", side_effect=self._fake_draft)
        self.draft = patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.conn.close)

    def _fake_draft(self, conn, pick_id, person, cfg, draft_kw, today):
        conn.execute("UPDATE daily_picks SET draft_path = 'x.md' WHERE id = ?", (pick_id,))
        conn.commit()
        return True

    def person(self, name, tier="staff", score=5.0, role="Researcher", evidence=None, org=None):
        pid = tracker.upsert_person(self.conn, name, org or self.org, pool="ready", in_tracker=0, role=role,
                                    pick_score=score, evidence_json=json.dumps(evidence or []),
                                    pick_parts=json.dumps({"role_tier": tier}))
        self.conn.commit()
        return pid

    def dive(self, discover_fn=None):
        return people.dive(self.conn, self.opp, DCFG, today=DAY, draft_kw={},
                           discover_fn=discover_fn or (lambda conn, org: None))

    def picked(self, res):
        return self.conn.execute("SELECT * FROM daily_picks WHERE id = ?", (res.pick_id,)).fetchone()


class Applied(DiveBase):
    def test_mark_applied_records_event(self):
        opp = tracker.add_opportunity(self.conn, self.org, "Another Intern")    # setUp's job is already applied
        people.mark_applied(self.conn, opp, DAY)
        self.assertEqual(self.conn.execute("SELECT status FROM opportunities WHERE id=?", (opp,)).fetchone()[0],
                         "applied")
        self.assertEqual(self.conn.execute("SELECT count(*) FROM events WHERE type='applied' "
                                           "AND opportunity_id=?", (opp,)).fetchone()[0], 1)


class Dive(DiveBase):
    def test_dive_prefers_lead_over_alum(self):
        alum = self.person("Alum Brown", tier="staff", score=9.0,
                           evidence=[{"signal": "brown", "quote": "Brown University", "url": None, "source": "page"}])
        lead = self.person("Prof Lead", tier="lead", score=2.0, role="Professor")
        res = self.dive()
        row = self.picked(res)
        self.assertEqual(row["person_id"], lead)
        self.assertEqual((row["purpose"], row["opportunity_id"], row["slot"]), ("dive", self.opp, people.DIVE_SLOT_BASE))
        self.assertNotEqual(row["person_id"], alum)

    def test_dive_alum_when_no_lead(self):
        self.person("Plain Staff", score=9.0)
        alum = self.person("Alum Brown", score=1.0,
                           evidence=[{"signal": "brown", "quote": "Brown University", "url": None, "source": "page"}])
        self.assertEqual(self.picked(self.dive())["person_id"], alum)

    def test_dive_name_in_posting_wins(self):
        self.person("Prof Lead", tier="lead", score=9.0, role="Professor")
        named = self.person("Grace Hopper", tier="student", score=1.0, role="PhD student")
        self.conn.execute("UPDATE opportunities SET notes = 'Supervised by Grace Hopper.' WHERE id = ?", (self.opp,))
        self.assertEqual(self.picked(self.dive())["person_id"], named)

    def test_dive_name_only_in_posting_text(self):
        self.person("Prof Lead", tier="lead", score=9.0, role="Professor")
        named = self.person("Grace Hopper", tier="student", score=1.0, role="PhD student")
        self.conn.execute("UPDATE opportunities SET notes = 'unrelated', posting_text = 'Work with Grace Hopper.' "
                          "WHERE id = ?", (self.opp,))
        self.assertEqual(self.picked(self.dive())["person_id"], named)

    def test_dive_warm_signals_robert_college_and_laidlaw(self):
        cfg = {**DCFG, "warm": {**DCFG["warm"], "robert_college": {"weight": 1.0, "keywords": [], "countries": [], "manual_only": True},
                                "laidlaw": {"weight": 1.0, "keywords": [], "countries": [], "manual_only": True}}}
        for sig in ("robert_college", "laidlaw"):
            self.conn.execute("DELETE FROM daily_picks")
            self.conn.execute("DELETE FROM people")
            self.person("Plain Staff", score=9.0)
            warm = self.person("Warm " + sig, score=1.0,
                               evidence=[{"signal": sig, "quote": "q", "url": None, "source": "candidate"}])
            res = people.dive(self.conn, self.opp, cfg, today=DAY, draft_kw={}, discover_fn=lambda c, o: None)
            self.assertEqual(self.picked(res)["person_id"], warm, sig)

    def test_dive_drafter_blocks_everyone(self):
        self.person("Prof Lead", tier="lead")
        self.person("Other Staff")
        self.draft.side_effect = lambda *a, **k: False
        res = self.dive()
        self.assertIsNone(res.pick_id)
        self.assertIn("blocked", res.reason)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM daily_picks").fetchone()[0], 0)

    def test_skip_dive_pick_does_not_refill(self):
        lead = self.person("Prof Lead", tier="lead")
        self.person("Daily Person", org=tracker.get_or_create_org(self.conn, "Org Z", hires_international="yes"))
        res = self.dive()
        row = people.skip(self.conn, res.pick_id, DCFG, today=DAY, draft_kw={})
        self.assertEqual((row["id"], row["status"]), (res.pick_id, "not_now"))
        self.assertEqual(self.conn.execute("SELECT count(*) FROM daily_picks").fetchone()[0], 1)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM daily_picks WHERE purpose='daily'").fetchone()[0], 0)

    def test_skip_dive_pick_never_dismisses_without_refill(self):
        lead = self.person("Prof Lead", tier="lead")
        res = self.dive()
        row = people.skip(self.conn, res.pick_id, DCFG, never=True, today=DAY, draft_kw={})
        self.assertEqual(row["status"], "never")
        self.assertEqual(self.conn.execute("SELECT pool FROM people WHERE id=?", (lead,)).fetchone()[0], "dismissed")
        self.assertEqual(self.conn.execute("SELECT count(*) FROM daily_picks").fetchone()[0], 1)

    def test_dive_best_score_with_job_fit_otherwise(self):
        self.person("Off Topic", score=5.0, role="Biologist")
        fit = self.person("On Topic", score=4.0, role="Perception robotics researcher")
        self.assertEqual(self.picked(self.dive())["person_id"], fit)

    def test_dive_nobody_returns_links_no_pick(self):
        calls = []
        res = self.dive(discover_fn=lambda conn, org: calls.append(org))
        self.assertIsNone(res.pick_id)
        self.assertEqual(calls, ["Lab X"])
        self.assertIn("nobody found at Lab X", res.reason)
        self.assertEqual(res.links, people.dive_search_urls("Lab X", "Vision Research Intern"))
        self.assertEqual(self.conn.execute("SELECT count(*) FROM daily_picks").fetchone()[0], 0)

    def test_dive_uses_discovery_once_then_picks(self):
        found = []
        res = self.dive(discover_fn=lambda conn, org: found.append(self.person("Found Lead", tier="lead")))
        self.assertEqual(self.picked(res)["person_id"], found[0])

    def test_dive_twice_same_pick(self):
        self.person("Prof Lead", tier="lead")
        first, second = self.dive(), self.dive()
        self.assertEqual(first.pick_id, second.pick_id)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM daily_picks").fetchone()[0], 1)
        self.assertEqual(self.draft.call_count, 1)

    def test_dive_respects_can_contact(self):
        self.person("Prof Lead", tier="lead")
        other = tracker.upsert_person(self.conn, "Old Contact", self.org)
        tracker.record_event(self.conn, "sent", person_id=other, at=DAY - timedelta(days=3))
        res = self.dive(discover_fn=lambda conn, org: self.fail("must not discover when pacing blocks"))
        self.assertIsNone(res.pick_id)
        self.assertIn("pacing", res.reason)

    def test_dive_slots_do_not_touch_daily_list(self):
        self.person("Prof Lead", tier="lead")
        self.dive()
        self.assertEqual(people._today_rows(self.conn, DAY.isoformat()), [])


class DiveNeedsApplied(DiveBase):
    """Rule 3: a draft says "I recently applied for <title>" only for a job marked applied."""

    def test_dive_refuses_job_not_marked_applied(self):
        self.person("Prof Lead", tier="lead")
        fresh = tracker.add_opportunity(self.conn, self.org, "Other Intern")
        self.conn.commit()
        res = people.dive(self.conn, fresh, DCFG, today=DAY, draft_kw={},
                          discover_fn=lambda c, o: self.fail("must not discover for an unapplied job"))
        self.assertIsNone(res.pick_id)
        self.assertIn("applied", res.reason)
        self.assertEqual(res.links, [])
        self.assertEqual(self.conn.execute("SELECT count(*) FROM daily_picks").fetchone()[0], 0)
        self.assertEqual(self.draft.call_count, 0)

    def test_dive_allowed_for_status_past_applied(self):
        self.person("Prof Lead", tier="lead")
        later = tracker.add_opportunity(self.conn, self.org, "Later Intern")
        self.conn.execute("UPDATE opportunities SET status = 'offer' WHERE id = ?", (later,))   # no applied event
        self.conn.commit()
        res = people.dive(self.conn, later, DCFG, today=DAY, draft_kw={}, discover_fn=lambda c, o: None)
        self.assertIsNotNone(res.pick_id)


class GivenUp(DiveBase):
    def test_given_up_org_not_in_daily_list(self):
        self.person("Prof Lead", tier="lead")
        self.assertIsNotNone(people.next_person(self.conn, DCFG, DAY, set()))
        chain.give_up(self.conn, self.org, DAY)
        self.assertIsNone(people.next_person(self.conn, DCFG, DAY, set()))


if __name__ == "__main__":
    unittest.main()
