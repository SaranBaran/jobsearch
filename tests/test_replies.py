"""Replies on Today step 2 (UI part 1, task 6): read-only Gmail scan, hits, answered / dismissed / manual.
No network: the IMAP object and the check function are fakes (example.org addresses only)."""
import tempfile
import unittest
from datetime import date
from pathlib import Path

from jobsearch import db, tracker
from jobsearch.agents import mailer, replies

DAY = date(2027, 1, 4)


class FakeIMAP:
    """Records every IMAP call; SEARCH finds mail only from the addresses in `has`."""

    def __init__(self, has=()):
        self.has, self.calls = set(has), []

    def select(self, box, readonly=False):
        self.calls.append(("select", box, readonly))
        return "OK", [b"1"]

    def search(self, charset, *criteria):
        self.calls.append(("search",) + criteria)
        addr = criteria[1].strip('"')
        return "OK", [b"7 8" if addr in self.has else b""]

    def __getattr__(self, name):            # any other command (store, fetch, copy...) is a failure here
        raise AssertionError(f"unexpected IMAP command {name}")


class RepliesSince(unittest.TestCase):
    def test_replies_since_readonly(self):
        imap = FakeIMAP(has={"ann@example.org"})
        got = mailer.replies_since(imap, {"ann@example.org": DAY, "bob@example.org": DAY,
                                          'bad"@example.org': DAY, "eve@example.org\n": DAY})
        self.assertEqual(got, {"ann@example.org"})
        self.assertEqual(imap.calls[0], ("select", "INBOX", True))
        self.assertTrue(all(c[0] in ("select", "search") for c in imap.calls))
        self.assertEqual(len([c for c in imap.calls if c[0] == "search"]), 2)     # the odd address is skipped
        self.assertIn("SINCE", imap.calls[1])


class ScanBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = db.connect(str(Path(self.tmp.name) / "t.db"))
        db.migrate(self.conn)
        org = tracker.get_or_create_org(self.conn, "Org A")
        self.ann = tracker.upsert_person(self.conn, "Ann Example", org, email="ann@example.org")
        self.bob = tracker.upsert_person(self.conn, "Bob Example", org, email="bob@example.org")
        self.lin = tracker.upsert_person(self.conn, "Lin Example", org, email="LinkedIn (to find)")
        for pid in (self.ann, self.bob, self.lin):
            tracker.record_event(self.conn, "sent", person_id=pid, at=date(2027, 1, 1))
        self.conn.commit()

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()


class Scan(ScanBase):
    def test_scan_adds_hits_once(self):
        seen = []

        def check(wanted):
            seen.append(dict(wanted))
            return {"ann@example.org"}
        self.assertIsNone(replies.scan(self.conn, DAY, check=check))
        self.assertEqual(seen[0], {"ann@example.org": date(2027, 1, 1), "bob@example.org": date(2027, 1, 1)})
        self.assertIsNone(replies.scan(self.conn, DAY, check=check))
        self.assertNotIn("ann@example.org", seen[1])          # an open hit is not looked for again
        hits = replies.open_hits(self.conn)
        self.assertEqual([(h["name"], h["org"], h["from_addr"], h["source"]) for h in hits],
                         [("Ann Example", "Org A", "ann@example.org", "gmail")])

    def test_scan_imap_error_returns_line(self):
        def check(wanted):
            raise OSError("socket closed for secret@example.org")
        self.assertEqual(replies.scan(self.conn, DAY, check=check), "Gmail check failed: OSError")
        self.assertEqual(self.conn.execute("SELECT count(*) FROM reply_hits").fetchone()[0], 0)

    def test_scan_nobody_emailed_skips_gmail(self):
        self.conn.execute("DELETE FROM events")
        self.conn.commit()

        def check(wanted):
            raise AssertionError("no login when there is nobody to look for")
        self.assertIsNone(replies.scan(self.conn, DAY, check=check))

    def test_answered_hit_not_found_again_for_the_same_mail(self):
        replies.scan(self.conn, DAY, check=lambda w: {"ann@example.org"})
        replies.answered(self.conn, replies.open_hits(self.conn)[0]["id"], DAY)
        seen = []
        replies.scan(self.conn, date(2027, 1, 5), check=lambda w: seen.append(dict(w)) or set())
        self.assertEqual(seen[0]["ann@example.org"], date(2027, 1, 5))      # looks only after the hit's day


class Actions(ScanBase):
    def test_close_after_send(self):
        replies.add_manual(self.conn, self.ann, DAY)
        replies.close_after_send(self.conn, self.ann, DAY)
        self.assertEqual(replies.open_hits(self.conn), [])
        self.assertEqual(self.conn.execute("SELECT count(*) FROM events WHERE type='replied'").fetchone()[0], 0)

    def test_answered_records_replied(self):
        replies.scan(self.conn, DAY, check=lambda w: {"ann@example.org"})
        hit = replies.open_hits(self.conn)[0]
        replies.answered(self.conn, hit["id"], DAY)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM events WHERE person_id=? AND type='replied'",
                                           (self.ann,)).fetchone()[0], 1)
        self.assertEqual(replies.open_hits(self.conn), [])
        self.assertEqual(self.conn.execute("SELECT answered_at FROM reply_hits").fetchone()[0], DAY.isoformat())
        replies.answered(self.conn, hit["id"], DAY)                           # twice: no second event
        self.assertEqual(self.conn.execute("SELECT count(*) FROM events WHERE type='replied'").fetchone()[0], 1)

    def test_dismiss_records_nothing(self):
        replies.scan(self.conn, DAY, check=lambda w: {"bob@example.org"})
        replies.dismiss(self.conn, replies.open_hits(self.conn)[0]["id"], DAY)
        self.assertEqual(replies.open_hits(self.conn), [])
        self.assertEqual(self.conn.execute("SELECT count(*) FROM events WHERE type='replied'").fetchone()[0], 0)

    def test_add_manual_once(self):
        replies.add_manual(self.conn, self.lin, DAY)
        replies.add_manual(self.conn, self.lin, DAY)
        hits = replies.open_hits(self.conn)
        self.assertEqual([(h["person_id"], h["source"]) for h in hits], [(self.lin, "manual")])


if __name__ == "__main__":
    unittest.main()
