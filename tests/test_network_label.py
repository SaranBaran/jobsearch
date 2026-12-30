"""The "Network" Gmail label: only on emails the app sent, and a failed label never touches the send."""
import time
from datetime import date

from jobsearch.agents import network_label
from tests.test_mailer import MailerBase
from tests.test_people_today import DAY1
from tests.test_web_c import WebBase

MID = "<abc.123@mail.example>"


class FakeIMAP:
    """All Mail with {message id: uid}. Only creating and adding the one label is allowed."""
    def __init__(self, mails, exists=False, refuse=False):
        self.mails, self.exists, self.refuse, self.stored, self.searches, self.created = mails, exists, refuse, [], [], []

    def login(self, user, password):
        return "OK", [b""]

    def logout(self):
        return "BYE", [b""]

    def list(self):
        return "OK", [b'(\\All \\HasNoChildren) "/" "[Gmail]/All Mail"']

    def create(self, name):
        self.created.append(name)
        return ("NO", [b"[ALREADYEXISTS]"]) if self.exists else ("OK", [b""])

    def select(self, box, readonly=False):
        self.box = box
        return "OK", [b"1"]

    def uid(self, cmd, *a):
        if cmd == "search":
            self.searches.append(a)
            uid = self.mails.get(a[a.index("Message-ID") + 1].strip('"'))
            return "OK", [str(uid).encode() if uid else b""]
        assert (cmd, a[1], a[2]) == ("store", "+X-GM-LABELS", "(Network)"), a
        if self.refuse:
            return "NO", [b""]
        self.stored.append(a[0])
        return "OK", [b""]

    def __getattr__(self, name):
        raise AssertionError(f"unexpected IMAP command {name}")


class Label(MailerBase):
    def add(self, mid, label):
        self.conn.execute("INSERT INTO sends (draft_path, text_hash, to_addr, sent_at, message_id, label) "
                          "VALUES ('d', ?, 'ann@example.org', '2027-01-04', ?, ?)", (mid, mid, label))
        self.conn.commit()

    def run_label(self, imap, tries=1):
        return network_label.run(self.conn, account="me@example.org", imap_factory=lambda: imap,
                                 password_fn=lambda a: "pw", tries=tries, wait=0)

    def labels(self):
        return [r[0] for r in self.conn.execute("SELECT label FROM sends ORDER BY id")]

    def test_a_new_send_is_waiting_for_its_label(self):
        res, _ = self.send(self.make_draft())
        self.assertTrue(res.sent, res.reason)
        self.assertEqual(self.labels(), ["todo"])

    def test_only_new_app_mail_is_labeled_once(self):
        self.add("<old@mail.example>", None)                     # sent before the label existed
        self.add(MID, "todo")
        imap = FakeIMAP({MID: 7, "<old@mail.example>": 3}, exists=True)
        self.assertIsNone(self.run_label(imap))
        self.assertEqual((imap.stored, imap.created), (["7"], ["Network"]))
        self.assertIn('"me@example.org"', imap.searches[0])      # from her own address only
        self.assertEqual(self.labels(), [None, "done"])
        self.assertIsNone(self.run_label(None))                  # nothing to do: no login at all

    def test_problems_leave_it_to_try_again(self):
        self.add(MID, "todo")
        self.add('<x" DELETE@mail.example>', "todo")             # an odd id never reaches the server
        self.assertIn("2", self.run_label(FakeIMAP({}), tries=2))
        self.assertIn("Network", self.run_label(FakeIMAP({MID: 7}, refuse=True)))

        def broken():
            raise OSError("secret detail")
        err = network_label.run(self.conn, account="me@example.org", imap_factory=broken, password_fn=lambda a: "pw")
        self.assertNotIn("secret", err)
        self.assertEqual(self.labels(), ["todo", "todo"])


class Page(WebBase):
    def test_label_failure_is_shown_with_a_retry(self):
        from fastapi.testclient import TestClient
        from jobsearch.web.app import create_app
        self.conn.execute("INSERT INTO sends (draft_path, text_hash, to_addr, sent_at, message_id, label) "
                          "VALUES ('d', 'h', 'ann@example.org', '2027-01-04', ?, 'todo')", (MID,))
        self.conn.commit()
        calls = []

        def labeler(conn):
            calls.append(1)
            if len(calls) == 1:
                return '"Network" label not added to 1 email yet'
            conn.execute("UPDATE sends SET label = 'done'")
            conn.commit()
        c = TestClient(create_app(self.db_path, today=lambda: DAY1, allowed_hosts=("testserver",), labeler=labeler,
                                  accept_check=lambda *a: [], reply_scan=lambda w: set()), follow_redirects=False)

        def wait_for(shown):
            for _ in range(100):
                if ("label not added" in c.get("/status").text) == shown:
                    return
                time.sleep(0.05)
            self.fail(f"label note shown={not shown}")
        wait_for(True)
        self.assertEqual(c.post("/mail/label").status_code, 303)
        wait_for(False)
        self.assertEqual(len(calls), 2)


del MailerBase, WebBase
