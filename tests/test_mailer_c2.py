"""C2 sender details: Reply-To, BCC and an HTML signature on app-sent email (mailer.py).

No network and no Keychain: RecordingSMTP subclasses smtplib.SMTP without a host (so it never connects)
and overrides sendmail(), so smtplib's real send_message() decides the recipients and strips the Bcc
header. Addresses are placeholders (example.org); the signature HTML is passed in, data/ is never read.
"""
import email
import smtplib
import unittest
from email import policy

from jobsearch.agents import mailer
try:                                            # `discover -s tests` loads tests as top-level modules
    from test_mailer import SECRET, SENDER, TO, TODAY, MailerBase
except ImportError:                             # `python -m unittest tests.test_mailer_c2`
    from .test_mailer import SECRET, SENDER, TO, TODAY, MailerBase

REPLY_TO = ["me@school.example.org", "me.personal@example.org"]
BCC = "me@school.example.org"
SIG_HTML = '<div class="sig"><b>Sam Student</b><br><img src="http://example.org/logo.png" alt="logo"></div>'


class RecordingSMTP(smtplib.SMTP):
    """smtplib.SMTP with no host (no connection); sendmail records what would go on the wire."""

    def __init__(self):
        super().__init__()
        self.calls, self.wire = [], []

    def login(self, user, password):
        self.calls.append(("login", user))

    def ehlo_or_helo_if_needed(self):          # send_message greets the server first; there is none here
        self.calls.append(("ehlo",))

    def sendmail(self, from_addr, to_addrs, msg, mail_options=(), rcpt_options=()):
        self.calls.append(("sendmail",))
        self.wire.append((from_addr, list(to_addrs), msg))
        return {}

    def quit(self):
        self.calls.append(("quit",))


class SenderDetailsTests(MailerBase):
    def send_c2(self, p, smtp=None, **kw):
        smtp = smtp or RecordingSMTP()
        kw.setdefault("signature", "")
        kw.setdefault("signature_html", "")
        kw.setdefault("reply_to", [])
        kw.setdefault("bcc", "")
        res = mailer.approve_and_send(self.conn, p, today=TODAY, smtp_factory=lambda: smtp,
                                      password_fn=lambda a: SECRET, sender=SENDER, **kw)
        return res, smtp

    def wire_message(self, smtp):
        _, _, raw = smtp.wire[0]
        return email.message_from_bytes(raw if isinstance(raw, bytes) else raw.encode(), policy=policy.default)

    def test_reply_to_both_and_bcc_set(self):
        msg = mailer.build_message(self.make_draft(), SENDER, "", reply_to=REPLY_TO, bcc=BCC)
        self.assertEqual(msg["Reply-To"], ", ".join(REPLY_TO))
        self.assertEqual(msg["Bcc"], BCC)
        res, smtp = self.send_c2(self.make_draft("e.txt"), reply_to=REPLY_TO, bcc=BCC)
        self.assertTrue(res.sent, res.reason)
        self.assertEqual(self.wire_message(smtp)["Reply-To"], ", ".join(REPLY_TO))

    def test_bcc_recipient_receives_but_header_not_in_sent_bytes(self):
        res, smtp = self.send_c2(self.make_draft(), reply_to=REPLY_TO, bcc=BCC)
        self.assertTrue(res.sent, res.reason)
        from_addr, to_addrs, raw = smtp.wire[0]
        self.assertEqual(from_addr, SENDER)
        self.assertEqual(sorted(to_addrs), sorted([TO, BCC]))
        raw = raw if isinstance(raw, bytes) else raw.encode()
        self.assertNotIn(b"\nBcc:", raw)
        self.assertIsNone(self.wire_message(smtp)["Bcc"])

    def test_html_alternative_has_signature_and_same_text(self):
        p = self.make_draft()
        plain = mailer.build_message(p, SENDER, "Sam Student\nBrown").get_content()
        msg = mailer.build_message(p, SENDER, "Sam Student\nBrown", signature_html=SIG_HTML)
        self.assertEqual(msg.get_content_type(), "multipart/alternative")
        self.assertEqual(msg.get_body(("plain",)).get_content(), plain)
        html = msg.get_body(("html",)).get_content()
        self.assertIn(SIG_HTML, html)                                 # inserted as-is
        self.assertIn("<p>Dear Dr. Doe,</p>", html)
        self.assertIn("<p>I read your paper.</p>", html)
        self.assertLess(html.index("Best regards,"), html.index(SIG_HTML))
        self.assertNotIn("Sam Student<", html.split(SIG_HTML)[0])     # the draft's short signature is replaced
        self.assertEqual(msg.get_body(("html",)).get_content_charset(), "utf-8")

    def test_no_config_plain_text_as_before(self):                     # C2 Review Focus 1
        p = self.make_draft()
        msg = mailer.build_message(p, SENDER, "")
        self.assertEqual(msg.get_content_type(), "text/plain")
        self.assertIsNone(msg["Reply-To"])
        self.assertIsNone(msg["Bcc"])
        res, smtp = self.send_c2(self.make_draft("e.txt"))
        self.assertTrue(res.sent, res.reason)
        _, to_addrs, _ = smtp.wire[0]
        self.assertEqual(to_addrs, [TO])
        wire = self.wire_message(smtp)
        self.assertEqual(wire.get_content_type(), "text/plain")
        self.assertIsNone(wire["Reply-To"])

    def test_invalid_reply_to_refuses(self):
        for kw in ({"reply_to": ["me@school.example.org", "not an address"]},
                   {"reply_to": ["x@example.org\r\nBcc: evil@example.org"]},
                   {"bcc": "nope"}):
            with self.subTest(kw=kw):
                res, smtp = self.send_c2(self.make_draft(), **kw)
                self.assertFalse(res.sent)
                self.assertIn("data/outreach.yaml", res.reason)
                self.assertEqual(smtp.calls, [])
                self.assertEqual(self.conn.execute("SELECT count(*) FROM sends").fetchone()[0], 0)

    def test_html_escapes_body(self):
        p = self.make_draft()
        p.write_text(p.read_text(encoding="utf-8").replace("I read your paper.",
                                                           "I read <script>alert(1)</script> & more."),
                     encoding="utf-8")
        html = mailer.build_message(p, SENDER, "", signature_html=SIG_HTML).get_body(("html",)).get_content()
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt; &amp; more.", html)

    def test_profile_defaults_used(self):
        # approve_and_send reads reply_to / bcc / the signature file from the profile when not passed.
        import tempfile
        from pathlib import Path
        from unittest import mock
        from jobsearch.agents import outreach
        with tempfile.TemporaryDirectory() as t:
            sig = Path(t) / "sig.html"
            sig.write_text(SIG_HTML, encoding="utf-8")
            prof = outreach.Profile(name="n", intro="i", reply_to=REPLY_TO, bcc=BCC,
                                    email_signature_html=str(sig))
            with mock.patch.object(outreach, "load_profile", return_value=prof):
                smtp = RecordingSMTP()
                res = mailer.approve_and_send(self.conn, self.make_draft(), today=TODAY,
                                              smtp_factory=lambda: smtp, password_fn=lambda a: SECRET,
                                              sender=SENDER, signature="")
        self.assertTrue(res.sent, res.reason)
        _, to_addrs, _ = smtp.wire[0]
        self.assertEqual(sorted(to_addrs), sorted([TO, BCC]))
        wire = self.wire_message(smtp)
        self.assertEqual(wire["Reply-To"], ", ".join(REPLY_TO))
        self.assertIn(SIG_HTML, wire.get_body(("html",)).get_content())

    def test_missing_signature_file_refuses(self):
        from unittest import mock
        from jobsearch.agents import outreach
        prof = outreach.Profile(name="n", intro="i", email_signature_html="/nonexistent/sig.html")
        with mock.patch.object(outreach, "load_profile", return_value=prof):
            res, smtp = self.send_c2(self.make_draft(), signature_html=None)
        self.assertFalse(res.sent)
        self.assertIn("email_signature_html", res.reason)
        self.assertEqual(smtp.calls, [])


    def test_unreadable_profile_refuses_when_defaults_needed(self):
        # T1: data/outreach.yaml cannot be read and reply_to / bcc / signature_html are not passed: refuse,
        # never send silently without Reply-To / Bcc.
        from unittest import mock
        from jobsearch.agents import outreach
        for missing in ("reply_to", "bcc", "signature_html"):
            with self.subTest(missing=missing):
                kw = {"reply_to": [], "bcc": "", "signature_html": ""}
                kw[missing] = None
                with mock.patch.object(outreach, "load_profile", side_effect=outreach.OutreachError("bad yaml")):
                    res, smtp = self.send_c2(self.make_draft(), **kw)
                self.assertFalse(res.sent)
                self.assertIn("data/outreach.yaml could not be read", res.reason)
                self.assertEqual(smtp.calls, [])
                self.assertEqual(self.conn.execute("SELECT count(*) FROM sends").fetchone()[0], 0)

    def test_unreadable_profile_fine_when_all_passed(self):
        from unittest import mock
        from jobsearch.agents import outreach
        with mock.patch.object(outreach, "load_profile", side_effect=outreach.OutreachError("bad yaml")):
            res, smtp = self.send_c2(self.make_draft())
        self.assertTrue(res.sent, res.reason)


if __name__ == "__main__":
    unittest.main()
