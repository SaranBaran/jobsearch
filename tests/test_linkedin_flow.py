"""LinkedIn connect-first flow (C2 task 2). No real IMAP: fakes only."""
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from jobsearch import db, tracker
from jobsearch.agents import chain, linkedin_flow as lf, people

TODAY = date(2027, 1, 20)
FROM = '"{} via LinkedIn" <invitations@linkedin.com>'
SUBJ = "{} accepted your invitation, explore their network"


class Base(unittest.TestCase):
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

    def li(self, pid, col):
        return self.conn.execute(f"SELECT {col} FROM people WHERE id=?", (pid,)).fetchone()[0]

    def sent_count(self, pid):
        return self.conn.execute("SELECT count(*) FROM events WHERE person_id=? AND type='sent'", (pid,)).fetchone()[0]


class Parse(unittest.TestCase):
    def test_plain_and_credentials(self):
        self.assertEqual(lf.parse_accept(FROM.format("Jane Doe"), SUBJ.format("Jane")), "Jane Doe")
        self.assertEqual(lf.parse_accept(FROM.format("Jane Doe, PhD"), SUBJ.format("Jane")), "Jane Doe")

    def test_ignores_other_sender_and_subject(self):
        self.assertIsNone(lf.parse_accept('"Jane Doe via LinkedIn" <spam@example.com>', SUBJ.format("Jane")))
        self.assertIsNone(lf.parse_accept(FROM.format("Jane Doe"), "Jane viewed your profile"))


class Marks(Base):
    def test_pending_and_no_answer_boundary(self):
        lf.mark_requested(self.conn, self.jane, TODAY - timedelta(days=20))
        lf.mark_requested(self.conn, self.bob, TODAY - timedelta(days=21))
        self.assertEqual([p["id"] for p in lf.pending(self.conn, TODAY)], [self.jane])
        self.assertEqual([p["id"] for p in lf.no_answer(self.conn, TODAY)], [self.bob])

    def test_connected_back_until_messaged_and_twice_one_event(self):
        lf.mark_requested(self.conn, self.jane, TODAY - timedelta(days=3))
        self.assertEqual(lf.connected_back(self.conn), [])
        lf.mark_accepted(self.conn, self.jane, TODAY - timedelta(days=1))
        self.assertEqual([p["id"] for p in lf.connected_back(self.conn)], [self.jane])
        self.assertEqual(lf.pending(self.conn, TODAY), [])
        self.conn.execute("INSERT INTO daily_picks (date, slot, kind, person_id, org_id, status) "
                          "VALUES (?,1,'person',?,?,'open')", (TODAY.isoformat(), self.jane, self.org))
        self.assertTrue(lf.mark_messaged(self.conn, self.jane, TODAY))
        self.assertFalse(lf.mark_messaged(self.conn, self.jane, TODAY))
        self.assertEqual(self.sent_count(self.jane), 1)
        self.assertEqual(lf.connected_back(self.conn), [])
        self.assertEqual(self.conn.execute("SELECT status FROM daily_picks").fetchone()[0], "sent")
        # a request alone is not a sent event
        self.assertEqual(self.sent_count(self.bob), 0)


class Acceptances(Base):
    def run_check(self, headers):
        """headers: (From, Subject), or (name, headline, day) as read from an email."""
        rows = [(h[2], h[0], h[1]) if len(h) == 3 else (TODAY.isoformat(), lf.parse_accept(*h), "") for h in headers]
        return lf.check_acceptances(self.conn, TODAY, fetch=lambda conn, today: (rows, lambda: None))

    def test_exact_match(self):
        lf.mark_requested(self.conn, self.jane, TODAY - timedelta(days=2))
        lf.mark_requested(self.conn, self.bob, TODAY - timedelta(days=2))
        got = self.run_check([(FROM.format("Jane Doe, PhD"), SUBJ.format("Jane"))])
        self.assertEqual(got, [self.jane])
        self.assertEqual(self.li(self.jane, "li_accepted_at"), TODAY.isoformat())
        self.assertIsNone(self.li(self.bob, "li_accepted_at"))

    def test_no_match_is_someone_new(self):
        lf.mark_requested(self.conn, self.jane, TODAY - timedelta(days=2))
        got = self.run_check([("Zed Nobody", "", "2027-01-18"), ("Org Page", "Security | Founder @ Org Page", "2027-01-18")])      # a company's page is no person
        self.assertEqual(got, [self.person("Zed Nobody")["id"]])
        self.assertIsNone(self.li(self.jane, "li_accepted_at"))
        self.assertIsNone(self.person("Org Page"))

    def test_ambiguous_accepts_neither(self):
        twin = tracker.upsert_person(self.conn, "Jane M. Doe", self.org, in_tracker=0)
        lf.mark_requested(self.conn, self.jane, TODAY - timedelta(days=2))
        lf.mark_requested(self.conn, twin, TODAY - timedelta(days=2))
        self.assertEqual(self.run_check([(FROM.format("Jane Doe"), SUBJ.format("Jane"))]), [])
        self.assertIsNone(self.li(self.jane, "li_accepted_at"))
        self.assertIsNone(self.li(twin, "li_accepted_at"))

    def test_a_late_answer_still_counts(self):
        lf.mark_requested(self.conn, self.jane, TODAY - timedelta(days=30))
        self.assertEqual(self.run_check([(FROM.format("Jane Doe"), SUBJ.format("Jane"))]), [self.jane])

    def test_a_request_she_forgot_to_note(self):
        """Invited on LinkedIn without "I sent the connection request": known when their drafted message waits for that."""
        for pid in (self.jane, self.bob):
            self.conn.execute("UPDATE people SET in_tracker = 1, status = 'drafted' WHERE id = ?", (pid,))
        self.conn.execute("UPDATE people SET email = 'bob@example.org' WHERE id = ?", (self.bob,))       # an email pick
        got = self.run_check([(FROM.format("Jane Doe"), SUBJ.format("Jane")), (FROM.format("Bob Roe"), SUBJ.format("Bob"))])
        self.assertEqual(got, [self.jane, self.bob])
        self.assertEqual([p["id"] for p in lf.connected_back(self.conn)], [self.jane])             # Bob's message is an email
        self.assertEqual((self.li(self.jane, "li_request_at"), self.li(self.jane, "li_accepted_at")), (TODAY.isoformat(),) * 2)

    def person(self, name):
        return self.conn.execute("SELECT p.*, g.name AS org FROM people p LEFT JOIN organizations g ON g.id = p.org_id WHERE p.name = ?", (name,)).fetchone()

    def test_a_new_connection_joins_the_tracker_with_the_company(self):
        got = self.run_check([("Ana New", "Software Engineer at Org B | Speaker", "2027-01-18"), ("Cy Blank", "Open source investigator", "2027-01-19")])
        ana, cy = self.person("Ana New"), self.person("Cy Blank")
        self.assertEqual(got, [ana["id"], cy["id"]])
        self.assertEqual((ana["org"], ana["role"], ana["li_accepted_at"], ana["in_tracker"], ana["status"]),
                         ("Org B", "Software Engineer at Org B | Speaker", "2027-01-18", 1, "new"))
        self.assertIsNone(cy["org"])                                             # no company in the headline: left blank
        self.assertEqual(lf.connected_back(self.conn), [])                       # nobody wrote a message for them
        self.assertFalse(people._org_held(self.conn, ana["org_id"], TODAY))
        self.assertEqual(self.run_check([("Ana New", "Software Engineer at Org C", "2027-01-20")]), [])       # known already

    def test_someone_already_messaged_is_only_marked(self):
        self.conn.execute("UPDATE people SET in_tracker = 1, status = 'sent', name = 'Bob (Rob) Roe' WHERE id = ?", (self.bob,))
        self.assertEqual(self.run_check([("Robert Roe", "Head of Org A", "2027-01-18")]), [self.bob])
        self.assertEqual(self.li(self.bob, "li_accepted_at"), "2027-01-18")
        self.assertEqual(lf.connected_back(self.conn), [])

    def test_never_means_never(self):
        self.conn.execute("UPDATE people SET pool = 'dismissed' WHERE id = ?", (self.jane,))
        self.assertEqual(self.run_check([("Jane Doe", "Analyst at Org B", "2027-01-18")]), [])


class Emails(unittest.TestCase):
    def test_one_person(self):
        html = ("<style>x</style><td>Al has accepted your invitation</td><a>Al Example, MBA</a><td>AI &amp; Law | Partner at Org B</td><a>Message</a>"
                "<p>Suggestions from Al’s network</p><a>Not Me</a><td>Dev at Org C</td>")
        self.assertEqual(lf.parse_people(FROM.format("Al Example, MBA"), SUBJ.format("Al"), html, ""), [("Al Example", "AI & Law | Partner at Org B")])

    def test_several_people(self):
        text = ("You have 2 new connections. Check out their profiles and start a conversation\n\nAl Example, PhD\nEditor at Org B\nView profile: https://x\n"
                "Message: https://y\n\nBo Example\n--\nView profile: https://x\nMessage: https://y\n-------\nThis email was intended for Me (Dev at Org D)")
        subject = "See Al’s and other people’s connections, experience, and more"
        self.assertEqual(lf.parse_people("LinkedIn <invitations@linkedin.com>", subject, "", text), [("Al Example", "Editor at Org B"), ("Bo Example", "")])
        self.assertEqual(lf.parse_people("LinkedIn <a@example.org>", subject, "", text), [])
        self.assertEqual(lf.parse_people("Al Example <invitations@linkedin.com>", "I want to connect", "", text), [])

    def test_company_in_a_headline(self):
        for headline, want in (("Innovation Lead at Org B", "Org B"), ("Project Coordinator presso Org B", "Org B"), ("Director at Org B & Professor at Example University", "Org B"),
                               ("Founder @ Org B | Speaker", "Org B"), ("Org K | ScM Security @ Brown", "Org K"), ("Math-CS @ Brown", "Brown University"),
                               ("Software Engineer - Org B", "Org B"), ("Senior Researcher / Fellow / Org K, Other", "Org K"), ("Helping teams | President, Org B | Adjunct Prof", "Org B"),
                               ("PhD Candidate, Example University", "Example University"), ("Analyst · Prev: Org K, Org B", None), ("Artist at heart", None),
                               ("Investigator | Prev at Org B", None), ("Technical artist, engineer, director", None), ("", None)):
            self.assertEqual(lf.company_of(headline, {"org k"}), want, headline)


class FakeImap:
    def __init__(self):
        self.calls = []

    def login(self, u, p):
        self.calls.append(("login",))

    def select(self, mailbox, readonly=False):
        self.calls.append(("select", mailbox, readonly))
        return "OK", [b"1"]

    def status(self, box, what):
        return "OK", [b'"INBOX" (UIDVALIDITY 7)']

    def uid(self, cmd, *args):
        self.calls.append(("uid", cmd, *args))
        if cmd == "SEARCH":
            return "OK", [b"5"]
        hdr = (f"Date: Mon, 04 Jan 2027 10:00:00 +0000\r\nFrom: {FROM.format('Jane Doe')}\r\nSubject: {SUBJ.format('Jane')}\r\n\r\n").encode()
        return "OK", [(b"5 (BODY[HEADER.FIELDS (FROM SUBJECT)]", hdr), b")"]

    def logout(self):
        self.calls.append(("logout",))


class DefaultFetcher(Base):
    def fetch(self, imap):
        return lf.fetch_people(self.conn, date(2027, 1, 5), imap_factory=lambda: imap, password_fn=lambda a: "x", account="me@gmail.com")

    def test_readonly_and_only_new_mail_next_time(self):
        imap = FakeImap()
        rows, done = self.fetch(imap)
        self.assertEqual(rows, [("2027-01-04", "Jane Doe", "")])
        self.assertIn(("select", "INBOX", True), imap.calls)
        search = next(c for c in imap.calls if c[:2] == ("uid", "SEARCH"))
        self.assertIn('"invitations@linkedin.com"', search)
        self.assertIn("06-Nov-2026", search)
        self.assertIn("BODY.PEEK", next(c for c in imap.calls if c[:2] == ("uid", "FETCH"))[3])
        self.assertEqual({c[1] for c in imap.calls if c[0] == "uid"}, {"SEARCH", "FETCH"})
        self.assertEqual(len(self.fetch(FakeImap())[0]), 1)              # not stored yet: read again
        done()
        imap = FakeImap()
        self.assertEqual(self.fetch(imap)[0], [])
        self.assertIn("6:*", next(c for c in imap.calls if c[:2] == ("uid", "SEARCH")))


class ChainAndHold(Base):
    def test_chain_moves_on_after_21_day_no_answer(self):
        chain.start(self.conn, self.org, TODAY - timedelta(days=40))
        tracker.record_event(self.conn, "sent", person_id=self.jane, at=TODAY - timedelta(days=30))
        # Jane's follow-up is owed unless she is "no answer"
        lf.mark_requested(self.conn, self.jane, TODAY - timedelta(days=21))
        step = chain.next_step(self.conn, self.org, TODAY)
        self.assertEqual(step.kind, "new_contact")
        self.conn.execute("UPDATE people SET li_request_at=? WHERE id=?",
                          ((TODAY - timedelta(days=20)).isoformat(), self.jane))
        self.assertEqual(chain.next_step(self.conn, self.org, TODAY).kind, "followup")

    def test_org_held_while_request_pending(self):
        self.assertFalse(people._org_held(self.conn, self.org, TODAY))
        lf.mark_requested(self.conn, self.jane, TODAY - timedelta(days=20))
        self.assertTrue(people._org_held(self.conn, self.org, TODAY))
        self.assertFalse(people._org_held(self.conn, self.org, TODAY + timedelta(days=1)))   # 21 days
        lf.mark_accepted(self.conn, self.jane, TODAY)
        self.assertTrue(people._org_held(self.conn, self.org, TODAY))      # accepted, message not sent yet
        lf.mark_messaged(self.conn, self.jane, TODAY)
        self.assertFalse(people._org_held(self.conn, self.org, TODAY))


class FinalFixes(Base):
    """C2 final review: I1 (accepted-but-unmessaged holds the org; a requested chain pick that expired is not
    done) and T2 ("Never" clears the LinkedIn state; dismissed people are left out of every LinkedIn list)."""

    def test_accepted_not_messaged_holds_org(self):
        lf.mark_requested(self.conn, self.jane, TODAY - timedelta(days=5))
        lf.mark_accepted(self.conn, self.jane, TODAY - timedelta(days=1))
        self.assertTrue(people._org_held(self.conn, self.org, TODAY))
        lf.mark_messaged(self.conn, self.jane, TODAY)
        self.assertFalse(people._org_held(self.conn, self.org, TODAY))

    def test_old_sent_before_acceptance_does_not_release(self):
        tracker.record_event(self.conn, "sent", person_id=self.jane, at=TODAY - timedelta(days=60))
        lf.mark_requested(self.conn, self.jane, TODAY - timedelta(days=5))
        lf.mark_accepted(self.conn, self.jane, TODAY - timedelta(days=1))
        self.assertTrue(people._org_held(self.conn, self.org, TODAY))

    def _chain_pick(self, person, status, day):
        self.conn.execute("INSERT INTO daily_picks (date, slot, kind, person_id, org_id, status, purpose) "
                          "VALUES (?, 200, 'person', ?, ?, ?, 'chain')", (day.isoformat(), person, self.org, status))
        self.conn.commit()

    def test_expired_chain_pick_with_request_not_done(self):
        chain.start(self.conn, self.org, TODAY - timedelta(days=20))
        self._chain_pick(self.jane, "expired", TODAY - timedelta(days=10))
        lf.mark_requested(self.conn, self.jane, TODAY - timedelta(days=9))
        self.assertNotIn(self.jane, chain._done_people(self.conn, self.org, TODAY))
        # the 21-day no-answer rule still makes her done later
        self.assertIn(self.jane, chain._done_people(self.conn, self.org, TODAY + timedelta(days=12)))

    def test_expired_chain_pick_without_request_still_done(self):
        chain.start(self.conn, self.org, TODAY - timedelta(days=20))
        self._chain_pick(self.bob, "expired", TODAY - timedelta(days=10))
        self.assertIn(self.bob, chain._done_people(self.conn, self.org, TODAY))

    def test_never_clears_linkedin_state(self):
        lf.mark_requested(self.conn, self.jane, TODAY - timedelta(days=5))
        lf.mark_accepted(self.conn, self.jane, TODAY - timedelta(days=1))
        self.conn.execute("UPDATE people SET li_message_path='x.txt' WHERE id=?", (self.jane,))
        people.dismiss(self.conn, self.jane)
        row = self.conn.execute("SELECT li_request_at, li_accepted_at, li_message_path FROM people WHERE id=?",
                                (self.jane,)).fetchone()
        self.assertEqual(tuple(row), (None, None, None))

    def test_dismissed_ignored_by_lists_and_hold(self):
        lf.mark_requested(self.conn, self.jane, TODAY - timedelta(days=5))          # pending
        lf.mark_requested(self.conn, self.bob, TODAY - timedelta(days=30))          # no answer
        carl = tracker.upsert_person(self.conn, "Carl Poe", self.org, in_tracker=0)
        lf.mark_requested(self.conn, carl, TODAY - timedelta(days=5))
        lf.mark_accepted(self.conn, carl, TODAY - timedelta(days=1))                 # connected back
        # dismissed by a direct write (old rows): every list and the hold ignore them
        self.conn.execute("UPDATE people SET pool='dismissed'")
        self.conn.commit()
        self.assertEqual(lf.pending(self.conn, TODAY), [])
        self.assertEqual(lf.no_answer(self.conn, TODAY), [])
        self.assertEqual(lf.connected_back(self.conn), [])
        self.assertFalse(people._org_held(self.conn, self.org, TODAY))


if __name__ == "__main__":
    unittest.main()
