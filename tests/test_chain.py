"""Per-org follow-up chain state (item C, task 1)."""
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from jobsearch import db, tracker
from jobsearch.agents import chain
from jobsearch.agents.chain import Step

START = date(2026, 12, 30)


class ChainBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = db.connect(str(Path(self.tmp.name) / "t.db"))
        db.migrate(self.conn)
        self.org = tracker.get_or_create_org(self.conn, "Org A", in_tracker=0, hires_international="yes")
        self.jane = tracker.upsert_person(self.conn, "Jane Doe", self.org, in_tracker=0)
        self.bob = tracker.upsert_person(self.conn, "Bob Roe", self.org, in_tracker=0)
        self.conn.commit()

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def ev(self, etype, day, person=None, opp=None):
        tracker.record_event(self.conn, etype, person_id=person, opportunity_id=opp, org_id=self.org, at=day)

    def status(self):
        return self.conn.execute("SELECT status FROM org_chains WHERE org_id=?", (self.org,)).fetchone()["status"]


class ChainState(ChainBase):
    def test_start_is_idempotent_and_reactivates(self):
        chain.start(self.conn, self.org, START)
        chain.start(self.conn, self.org, START)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM org_chains").fetchone()[0], 1)
        self.assertEqual(self.status(), "active")
        chain.give_up(self.conn, self.org, START)
        self.assertEqual(self.status(), "given_up")
        self.assertEqual(chain.given_up_orgs(self.conn), {self.org})
        chain.start(self.conn, self.org, START)
        self.assertEqual(self.status(), "active")
        self.assertEqual(chain.given_up_orgs(self.conn), set())

    def test_applied_does_not_stop_chain(self):
        chain.start(self.conn, self.org, START)
        opp = tracker.add_opportunity(self.conn, self.org, "Intern")
        self.ev("applied", date(2027, 1, 2), opp=opp)
        self.assertIsNone(chain.stop_reason(self.conn, self.org))

    def test_reply_stops_chain(self):
        chain.start(self.conn, self.org, START)
        self.ev("sent", date(2027, 1, 1), person=self.jane)
        self.ev("replied", date(2027, 1, 4), person=self.jane)
        self.assertEqual(chain.stop_reason(self.conn, self.org), "replied (Jane Doe, 2027-01-04)")
        self.assertIsNone(chain.next_step(self.conn, self.org, date(2027, 2, 1)))
        self.assertEqual(self.status(), "stopped")

    def test_reply_before_start_is_ignored(self):
        self.ev("replied", date(2026, 12, 1), person=self.jane)
        chain.start(self.conn, self.org, START)
        self.assertIsNone(chain.stop_reason(self.conn, self.org))

    def test_rejected_on_job_stops_chain(self):
        chain.start(self.conn, self.org, START)
        opp = tracker.add_opportunity(self.conn, self.org, "Intern")
        self.ev("rejected", date(2027, 1, 5), opp=opp)
        self.assertTrue(chain.stop_reason(self.conn, self.org).startswith("rejected"))
        self.assertIsNone(chain.next_step(self.conn, self.org, date(2027, 1, 6)))

    def test_given_up_org_has_no_step(self):
        chain.start(self.conn, self.org, START)
        chain.give_up(self.conn, self.org, START)
        self.assertIsNone(chain.next_step(self.conn, self.org, date(2027, 3, 1)))

    def test_no_chain_no_step(self):
        self.assertIsNone(chain.next_step(self.conn, self.org, date(2027, 3, 1)))


class ChainSteps(ChainBase):
    def setUp(self):
        super().setUp()
        chain.start(self.conn, self.org, START)

    def test_followup_due_at_10_days(self):
        self.ev("sent", date(2027, 1, 1), person=self.jane)
        self.assertEqual(chain.next_step(self.conn, self.org, date(2027, 1, 11)),
                         Step("followup", self.jane, date(2027, 1, 11)))
        self.assertIsNone(chain.next_step(self.conn, self.org, date(2027, 1, 10)))

    def test_one_followup_per_person(self):
        self.ev("sent", date(2027, 1, 1), person=self.jane)
        self.ev("sent", date(2027, 1, 11), person=self.jane)
        step = chain.next_step(self.conn, self.org, date(2027, 1, 25))
        self.assertEqual(step, Step("new_contact", None, date(2027, 1, 25)))

    def test_new_contact_after_14_days(self):
        # Spec timeline: Day 0 sent, Day 10 follow-up, Day 24 contact 2 (14 days after the LATEST message,
        # the same rule as can_contact's org wait).
        self.ev("sent", date(2027, 1, 1), person=self.jane)
        self.ev("sent", date(2027, 1, 11), person=self.jane)
        self.assertIsNone(chain.next_step(self.conn, self.org, date(2027, 1, 24)))
        self.assertEqual(chain.next_step(self.conn, self.org, date(2027, 1, 25)),
                         Step("new_contact", None, date(2027, 1, 25)))

    def test_new_contact_due_matches_can_contact(self):
        self.ev("sent", date(2027, 1, 1), person=self.jane)
        self.ev("sent", date(2027, 1, 11), person=self.jane)
        step = chain.next_step(self.conn, self.org, date(2027, 3, 1))
        self.assertFalse(tracker.can_contact(self.conn, self.org, self.bob, step.due - timedelta(days=1)).ok)
        self.assertTrue(tracker.can_contact(self.conn, self.org, self.bob, step.due).ok)

    def _chain_pick(self, person, status):
        self.conn.execute("INSERT INTO daily_picks (date, slot, kind, person_id, org_id, status, purpose) "
                          "VALUES ('2027-01-11', 200, 'person', ?, ?, ?, 'chain')", (person, self.org, status))
        self.conn.commit()

    def test_skipped_followup_person_is_done(self):
        for status in ("never", "not_now", "expired"):
            self.conn.execute("DELETE FROM daily_picks")
            self.conn.execute("DELETE FROM events")
            self.ev("sent", date(2027, 1, 1), person=self.jane)
            self._chain_pick(self.jane, status)
            self.assertIsNone(chain.next_step(self.conn, self.org, date(2027, 1, 12)), status)
            self.assertEqual(chain.next_step(self.conn, self.org, date(2027, 1, 15)),
                             Step("new_contact", None, date(2027, 1, 15)), status)

    def test_dismissed_person_gets_no_followup(self):
        self.ev("sent", date(2027, 1, 1), person=self.jane)
        self.conn.execute("UPDATE people SET pool = 'dismissed' WHERE id = ?", (self.jane,))
        self.conn.commit()
        self.assertEqual(chain.next_step(self.conn, self.org, date(2027, 1, 15)),
                         Step("new_contact", None, date(2027, 1, 15)))

    def test_open_or_sent_chain_pick_keeps_followup(self):
        self.ev("sent", date(2027, 1, 1), person=self.jane)
        self._chain_pick(self.jane, "sent")
        self.assertEqual(chain.next_step(self.conn, self.org, date(2027, 1, 11)).kind, "followup")

    def test_restart_after_old_reply_is_not_paused_again(self):
        # An out-of-office reply on 01-03 paused the chain; she restarts it on 01-20. The reply check
        # must search from the restart, not from the first message, or the chain pauses forever.
        self.ev("sent", date(2027, 1, 1), person=self.jane)
        self.conn.execute("UPDATE people SET email = 'jane@example.org' WHERE id = ?", (self.jane,))
        self.conn.commit()

        def check(addresses, since):
            return "jane@example.org" if since <= date(2027, 1, 3) else None

        self.assertIsNone(chain.next_step(self.conn, self.org, date(2027, 1, 11), reply_check=check))
        self.assertEqual(self.status(), "paused")
        chain.start(self.conn, self.org, date(2027, 1, 20))
        seen = []

        def check2(addresses, since):
            seen.append(since)
            return check(addresses, since)

        step = chain.next_step(self.conn, self.org, date(2027, 1, 20), reply_check=check2)
        self.assertEqual(seen, [date(2027, 1, 20)])
        self.assertEqual(self.status(), "active")
        self.assertEqual(step.kind, "followup")

    def test_nobody_contacted_yet_new_contact_is_due(self):
        self.assertEqual(chain.next_step(self.conn, self.org, START), Step("new_contact", None, START))

    def test_new_contact_waits_for_pending_followup(self):
        self.ev("sent", date(2027, 1, 1), person=self.jane)
        self.ev("sent", date(2027, 1, 3), person=self.bob)
        # Jane's follow-up (01-11) is due, so it comes first; Bob's is not due yet.
        self.assertEqual(chain.next_step(self.conn, self.org, date(2027, 1, 11)).kind, "followup")
