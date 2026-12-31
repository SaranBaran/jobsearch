"""Approve & send + reply check (item C, task 4).

No network and no real Keychain: FakeSMTP stands in for smtplib.SMTP_SSL, FakeImap for imaplib, and
password_fn is a lambda. Addresses are placeholders (example.org).
"""
import json
import smtplib
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from jobsearch import db, tracker
from jobsearch.agents import chain, mailer, reviewer

TODAY = date(2027, 1, 5)
SENDER = "me@example.org"
TO = "jane@example.org"
SECRET = "abcd efgh ijkl mnop"
RULE = "-" * 60


class FakeSMTP:
    """Records every call; never touches the network."""
    instances = []

    def __init__(self, fail_login=False):
        self.calls, self.sent, self.fail_login = [], [], fail_login
        FakeSMTP.instances.append(self)

    def login(self, user, password):
        self.calls.append(("login", user))
        if self.fail_login:
            raise smtplib.SMTPAuthenticationError(535, f"bad credentials for {password}".encode())

    def send_message(self, msg):
        self.calls.append(("send_message",))
        self.sent.append(msg)

    def quit(self):
        self.calls.append(("quit",))


class FakeImap:
    def __init__(self, hits=()):
        self.calls, self.hits = [], set(hits)

    def login(self, user, password):
        self.calls.append(("login", user))

    def select(self, mailbox, readonly=False):
        self.calls.append(("select", mailbox, readonly))
        return "OK", [b"3"]

    def search(self, charset, *crit):
        self.calls.append(("search", *crit))
        addr = crit[1].strip('"')
        return "OK", [b"7" if addr in self.hits else b""]

    def logout(self):
        self.calls.append(("logout",))


class MailerBase(unittest.TestCase):
    def setUp(self):
        FakeSMTP.instances = []
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        self.conn = db.connect(str(self.d / "t.db"))
        db.migrate(self.conn)
        self.org = tracker.get_or_create_org(self.conn, "Org A", in_tracker=0, hires_international="yes")
        self.jane = tracker.upsert_person(self.conn, "Jane Doe", self.org, in_tracker=0, email=TO)
        self.conn.commit()

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def make_draft(self, name="d.txt", *, kind="informational", channel="email", to=TO, header_to=None,
                   verdict="pass", person=None):
        """A draft in outreach.draft's file format plus its .facts.json record, reviewed with `verdict`."""
        p = self.d / name
        header_to = to if header_to is None else header_to
        p.write_text("=== DRAFT: not sent. Read it, then copy it into your mail client or LinkedIn yourself. ===\n"
                     f"To: {header_to}\nSubject: Question about your work\n{RULE}\n"
                     "Dear Dr. Doe,\n\nI read your paper.\n\nBest regards,\nSam Student\n", encoding="utf-8")
        rec = {"kind": kind, "channel": channel, "person_id": person or self.jane, "org_id": self.org,
               "to": to, "subject": "Question about your work"}
        p.with_suffix(".facts.json").write_text(json.dumps(rec), encoding="utf-8")
        if verdict:
            reviewer.save_report(self.conn, reviewer.Report(path=str(p), kind="draft", verdict=verdict,
                                                            file_hash=reviewer.file_hash(p)))
        return p

    def send(self, p, smtp=None, **kw):
        smtp = smtp or FakeSMTP()
        kw.setdefault("signature", "")
        for key, empty in (("signature_html", ""), ("reply_to", []), ("bcc", "")):
            kw.setdefault(key, empty)                 # never read the real data/outreach.yaml
        return mailer.approve_and_send(self.conn, p, today=TODAY, smtp_factory=lambda: smtp,
                                       password_fn=lambda a: SECRET, sender=SENDER, **kw), smtp

    def assert_refused(self, res, smtp, reason_part):
        self.assertFalse(res.sent)
        self.assertIn(reason_part, res.reason)
        self.assertEqual(smtp.calls, [])          # never even connected
        self.assertEqual(self.conn.execute("SELECT count(*) FROM sends").fetchone()[0], 0)


class SendTests(MailerBase):
    def test_send_once_then_already_sent(self):                          # Review Focus 1
        p = self.make_draft()
        res, smtp = self.send(p)
        self.assertTrue(res.sent, res.reason)
        self.assertEqual([c[0] for c in smtp.calls], ["login", "send_message", "quit"])
        res2, smtp2 = self.send(p)
        self.assertFalse(res2.sent)
        self.assertEqual(res2.reason, "already sent")
        self.assertEqual(smtp2.calls, [])
        self.assertEqual(self.conn.execute("SELECT count(*) FROM sends").fetchone()[0], 1)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM events WHERE type='sent'").fetchone()[0], 1)

    def test_attachments_go_along_and_a_missing_one_stops_the_send(self):
        cv = self.d / "cv.pdf"
        cv.write_bytes(b"%PDF-1")
        p = self.make_draft()
        res, smtp = self.send(p, attachments=[cv, self.d / "gone.pdf"])
        self.assert_refused(res, smtp, "attachment not found: gone.pdf")
        res, smtp = self.send(p, attachments=[cv], signature_html="<b>Sam</b>")
        self.assertTrue(res.sent, res.reason)
        msg = smtp.sent[0]
        self.assertEqual([(a.get_filename(), a.get_content_type(), a.get_content()) for a in msg.iter_attachments()], [("cv.pdf", "application/pdf", b"%PDF-1")])
        self.assertIn("I read your paper.", msg.get_body(("plain",)).get_content())

    def test_edited_after_review_refuses(self):                          # Review Focus 2
        p = self.make_draft()
        p.write_text(p.read_text(encoding="utf-8") + "P.S. one more line\n", encoding="utf-8")
        res, smtp = self.send(p)
        self.assert_refused(res, smtp, "edited since review: re-check first")

    def test_stale_expected_hash_refuses(self):
        p = self.make_draft()
        res, smtp = self.send(p, expected_hash="0" * 64)
        self.assert_refused(res, smtp, "draft changed since you looked: reload")

    def test_matching_expected_hash_sends(self):
        p = self.make_draft()
        res, smtp = self.send(p, expected_hash=reviewer.file_hash(p))
        self.assertTrue(res.sent, res.reason)
        self.assertEqual(len(smtp.sent), 1)

    def test_draft_file_read_once(self):
        # Review, checks and the message all come from ONE read of the file.
        from unittest import mock
        p = self.make_draft()
        h = reviewer.file_hash(p)
        real_bytes, real_text = Path.read_bytes, Path.read_text
        reads = []

        def rb(self_, *a, **k):
            if self_.resolve() == p.resolve():
                reads.append("bytes")
            return real_bytes(self_, *a, **k)

        def rt(self_, *a, **k):
            if self_.resolve() == p.resolve():
                reads.append("text")
            return real_text(self_, *a, **k)

        with mock.patch.object(Path, "read_bytes", rb), mock.patch.object(Path, "read_text", rt):
            res, smtp = self.send(p, expected_hash=h)
        self.assertTrue(res.sent, res.reason)
        self.assertEqual(reads, ["bytes"])

    def test_never_reviewed_refuses(self):
        res, smtp = self.send(self.make_draft(verdict=None))
        self.assert_refused(res, smtp, "edited since review: re-check first")

    def test_needs_you_verdict_refuses(self):
        res, smtp = self.send(self.make_draft(verdict="needs_you"))
        self.assert_refused(res, smtp, "needs_you")

    def test_pass_with_ok_sends(self):
        res, _ = self.send(self.make_draft(verdict="pass_with_ok"))
        self.assertTrue(res.sent, res.reason)

    def test_linkedin_draft_refuses(self):
        p = self.make_draft(channel="linkedin", to="https://www.linkedin.com/in/jane-doe")
        res, smtp = self.send(p)
        self.assert_refused(res, smtp, "not an email draft")

    def test_no_email_refuses(self):
        res, smtp = self.send(self.make_draft(to=None, header_to="[NO EMAIL IN TRACKER]"))
        self.assert_refused(res, smtp, "no valid To: address")

    def test_edited_to_header_refuses(self):
        res, smtp = self.send(self.make_draft(header_to="someone.else@example.org"))
        self.assert_refused(res, smtp, "To: line")

    def test_no_record_refuses(self):
        p = self.make_draft()
        p.with_suffix(".facts.json").unlink()
        res, smtp = self.send(p)
        self.assert_refused(res, smtp, "no draft record")

    def test_no_sender_refuses(self):
        p = self.make_draft()
        res = mailer.approve_and_send(self.conn, p, today=TODAY, smtp_factory=FakeSMTP,
                                      password_fn=lambda a: SECRET, sender="", signature="",
                                      signature_html="", reply_to=[], bcc="")
        self.assertFalse(res.sent)
        self.assertIn("gmail_address", res.reason)
        self.assertEqual(FakeSMTP.instances, [])

    def test_can_contact_block_refuses(self):
        bob = tracker.upsert_person(self.conn, "Bob Roe", self.org, in_tracker=0, email="bob@example.org")
        tracker.record_event(self.conn, "sent", person_id=bob, at=TODAY - timedelta(days=3))
        res, smtp = self.send(self.make_draft())
        self.assert_refused(res, smtp, "pacing")

    def test_followup_uses_thread(self):
        tracker.record_event(self.conn, "sent", person_id=self.jane, at=TODAY - timedelta(days=10))
        res, _ = self.send(self.make_draft(kind="followup"))
        self.assertTrue(res.sent, res.reason)   # same person, same thread: org pacing skipped

    def test_success_records_sent_event_and_followup(self):
        p = self.make_draft()
        self.conn.execute("INSERT INTO daily_picks (date, slot, kind, person_id, org_id, draft_path) "
                          "VALUES (?, 1, 'person', ?, ?, ?)", (TODAY.isoformat(), self.jane, self.org, str(p)))
        self.conn.commit()
        res, smtp = self.send(p)
        self.assertTrue(res.sent, res.reason)
        msg = smtp.sent[0]
        self.assertEqual((msg["To"], msg["From"], msg["Subject"]), (TO, SENDER, "Question about your work"))
        person = self.conn.execute("SELECT status, last_contacted FROM people WHERE id=?", (self.jane,)).fetchone()
        self.assertEqual((person["status"], person["last_contacted"]), ("sent", TODAY.isoformat()))
        fu = self.conn.execute("SELECT due_at FROM follow_ups WHERE person_id=? AND done=0", (self.jane,)).fetchone()
        self.assertEqual(fu["due_at"], (TODAY + timedelta(days=10)).isoformat())
        ev = self.conn.execute("SELECT notes FROM events WHERE type='sent'").fetchone()
        self.assertEqual(ev["notes"], "sent by app after approval: d.txt")
        row = self.conn.execute("SELECT * FROM sends").fetchone()
        self.assertEqual((row["text_hash"], row["to_addr"], row["person_id"], row["org_id"]),
                         (mailer.text_hash(p), TO, self.jane, self.org))
        self.assertEqual(row["message_id"], msg["Message-ID"])
        self.assertEqual(self.conn.execute("SELECT status FROM daily_picks").fetchone()["status"], "sent")

    def test_signature_replaced(self):
        p = self.make_draft()
        msg = mailer.build_message(p, SENDER, "Sam Student\nBrown University\nsam@example.org")
        body = msg.get_content()
        self.assertTrue(body.startswith("Dear Dr. Doe,"))
        self.assertNotIn("=== DRAFT", body)
        self.assertNotIn("Subject:", body)
        self.assertTrue(body.rstrip().endswith("Best regards,\nSam Student\nBrown University\nsam@example.org"))
        self.assertEqual(body.count("Sam Student"), 1)

    def test_no_signature_keeps_drafts_and_notes(self):
        p = self.make_draft()
        body = mailer.build_message(p, SENDER, "").get_content()
        self.assertTrue(body.rstrip().endswith("Best regards,\nSam Student"))
        res, _ = self.send(p, signature="")
        self.assertTrue(res.sent)
        self.assertIn("NOTE", res.reason)
        self.assertIn("email_signature", res.reason)

    def test_login_failure_message_has_no_secret(self):
        p = self.make_draft()
        res, smtp = self.send(p, smtp=FakeSMTP(fail_login=True))
        self.assertFalse(res.sent)
        self.assertEqual(res.reason, "Gmail login failed: check the app password")
        self.assertNotIn(SECRET, res.reason)
        self.assertNotIn("send_message", [c[0] for c in smtp.calls])
        # nothing recorded: a later click (after fixing the password) can still send it
        self.assertEqual(self.conn.execute("SELECT count(*) FROM sends").fetchone()[0], 0)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM events WHERE type='sent'").fetchone()[0], 0)


class ReplyTests(MailerBase):
    def test_reply_from_uses_examine_not_select(self):
        imap = FakeImap(hits={TO})
        got = mailer.reply_from(imap, ["bad addr\r\nX", "nobody@example.org", TO], date(2027, 1, 2))
        self.assertEqual(got, TO)
        self.assertIn(("select", "INBOX", True), imap.calls)                 # readonly=True sends EXAMINE
        searches = [c for c in imap.calls if c[0] == "search"]
        self.assertEqual(searches, [("search", "FROM", '"nobody@example.org"', "SINCE", "02-Jan-2027"),
                                    ("search", "FROM", f'"{TO}"', "SINCE", "02-Jan-2027")])
        self.assertIsNone(mailer.reply_from(FakeImap(), [TO], date(2027, 1, 2)))

    def test_chain_pauses_on_found_reply(self):                          # Review Focus 4
        chain.start(self.conn, self.org, date(2026, 12, 30))
        tracker.record_event(self.conn, "sent", person_id=self.jane, at=date(2027, 1, 1))
        seen = []

        def check(addresses, since):
            seen.append((addresses, since))
            return TO

        self.assertIsNone(chain.next_step(self.conn, self.org, date(2027, 1, 20), reply_check=check))
        self.assertEqual(seen, [([TO], date(2027, 1, 1))])
        row = self.conn.execute("SELECT status, note FROM org_chains WHERE org_id=?", (self.org,)).fetchone()
        self.assertEqual((row["status"], row["note"]), ("paused", f"reply found from {TO}: mark it"))

    def test_chain_runs_when_no_reply(self):
        chain.start(self.conn, self.org, date(2026, 12, 30))
        tracker.record_event(self.conn, "sent", person_id=self.jane, at=date(2027, 1, 1))
        step = chain.next_step(self.conn, self.org, date(2027, 1, 20), reply_check=lambda a, s: None)
        self.assertEqual((step.kind, step.person_id), ("followup", self.jane))


if __name__ == "__main__":
    unittest.main()
