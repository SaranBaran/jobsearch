"""Gmail job alerts: read-only IMAP, Keychain password, LinkedIn links stored only, ATS lookup.

No network and no real Keychain: FakeImap stands in for imaplib, FakeFetcher for the web, and a fake
`run` for the `security` binary. The fixture email is synthetic (made-up companies, placeholder address).
"""
import ast
import contextlib
import imaplib
import io
import re
import tempfile
import traceback
import unittest
from email.message import EmailMessage
from pathlib import Path
from unittest import mock

from jobsearch import cli, db, keys
from jobsearch.config import ROOT, settings
from jobsearch.agents import mail_alerts, scout_fetch
from jobsearch.agents.scout_fetch import FetchError

FIXTURE = Path(__file__).parent / "fixtures" / "scout" / "alert_linkedin.eml"
CFG = settings["scout"]
PROFILE = {"big_tech": [], "alert_senders": ["jobalerts-noreply@linkedin.com"]}
ACCOUNT = "you@example.com"
# The only module allowed to use smtplib: it sends one draft after the owner approves it (CLAUDE.md rule 1).
MAILER = ROOT / "src" / "jobsearch" / "agents" / "mailer.py"
# The only module allowed to change the mailbox, and only with these two calls: it opens the folder and adds the
# "Network" label to mail the app sent (owner decision 2026-12-30). Any other change there still fails.
LABELER = ROOT / "src" / "jobsearch" / "agents" / "network_label.py"
LABELER_CALLS = ["imap.select(box)", "imap.uid('store', u.decode(), '+X-GM-LABELS', f'({LABEL})')"]
CLI_ACCOUNT = "tester@example.org"      # the CLI treats @example.com as the unset placeholder


def alert_email(jobs, subject="alert"):
    """A small synthetic alert email: jobs = [(id, title, org, location)]."""
    cards = "".join(f'<tr><td><a href="https://www.linkedin.com/comm/jobs/view/{j}/?trk=x">{t}</a>'
                    f"<p>{o} &middot; {l}</p></td></tr>" for j, t, o, l in jobs)
    m = EmailMessage()
    m["From"] = "jobalerts-noreply@linkedin.com"
    m["Subject"] = subject
    m.set_content("plain part")
    m.add_alternative(f"<html><body><table>{cards}</table></body></html>", subtype="html")
    return bytes(m)


def no_jobs_email():
    m = EmailMessage()
    m["From"] = "jobalerts-noreply@linkedin.com"
    m["Subject"] = "Your weekly summary"
    m.set_content("x")
    m.add_alternative('<html><body><p>No new jobs.</p><a href="https://www.linkedin.com/feed">Feed</a></body></html>',
                      subtype="html")
    return bytes(m)


class FakeImap:
    """Records every call. messages = {uid: raw bytes}; login_error makes login() raise it."""

    def __init__(self, messages=None, uidvalidity=7, login_error=None):
        self.messages = dict(messages or {})
        self.uidvalidity = uidvalidity
        self.login_error = login_error
        self.calls = []

    def login(self, user, password):
        self.calls.append(("login", user))            # the password itself is not recorded
        if self.login_error:
            raise self.login_error
        return "OK", [b"logged in"]

    def status(self, mailbox, names):
        self.calls.append(("status", mailbox, names))
        return "OK", [f'"{mailbox}" (UIDVALIDITY {self.uidvalidity})'.encode()]

    def select(self, mailbox="INBOX", readonly=False):
        self.calls.append(("select", mailbox, readonly))
        return "OK", [str(len(self.messages)).encode()]

    def uid(self, command, *args):
        self.calls.append(("uid", command.lower()) + args)
        if command.lower() == "search":
            uids = sorted(self.messages)
            if "UID" in args:
                lo = int(args[args.index("UID") + 1].split(":")[0])
                # Real IMAP: "n:*" always matches the highest UID, even when it is below n.
                uids = [u for u in uids if u >= lo] or uids[-1:]
            return "OK", [" ".join(map(str, uids)).encode()]
        if command.lower() == "fetch":
            u = int(args[0])
            return "OK", [(f"1 (UID {u} BODY[] {{{len(self.messages[u])}}}".encode(), self.messages[u]), b")"]
        raise AssertionError(f"unexpected IMAP command {command}")

    def logout(self):
        self.calls.append(("logout",))
        return "BYE", [b""]

    def names(self):
        return [c[0] if c[0] != "uid" else f"uid:{c[1]}" for c in self.calls]


class FakeFetcher:
    """Serves canned JSON by URL; anything else is a 404. Records every URL asked for."""

    def __init__(self, routes=None):
        self.routes = routes or {}
        self.seen = []

    def get_json(self, url, method="GET", body=None):
        self.seen.append(url)
        if scout_fetch.is_linkedin(url):
            raise scout_fetch.Blocked("linkedin")
        if url in self.routes:
            return self.routes[url]
        raise FetchError("HTTP 404")

    def get_text(self, url):
        self.seen.append(url)
        raise FetchError("HTTP 404")


GH_LIST = "https://boards-api.greenhouse.io/v1/boards/acmerobotics/jobs"
GH_JOB = "https://boards-api.greenhouse.io/v1/boards/acmerobotics/jobs/4242"
GH_ROUTES = {
    GH_LIST: {"jobs": [{"id": 4242, "title": "Robotics Research Intern", "location": {"name": "Berlin"},
                        "absolute_url": "https://boards.greenhouse.io/acmerobotics/jobs/4242"}]},
    GH_JOB: {"id": 4242, "title": "Robotics Research Intern", "location": {"name": "Berlin"},
             "absolute_url": "https://boards.greenhouse.io/acmerobotics/jobs/4242",
             "content": "&lt;p&gt;Summer 2027 research internship in our robot perception lab.&lt;/p&gt;",
             "company_name": "Acme Robotics"},
}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.conn = db.connect(self.dir / "t.db")
        db.migrate(self.conn)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def run_alerts(self, imap, fetcher=None, dry_run=False, days=14):
        fetcher = fetcher or FakeFetcher()
        rep = mail_alerts.run_alerts(self.conn, ACCOUNT, PROFILE, CFG, imap_factory=lambda: imap,
                                     fetcher=fetcher, postings_dir=self.dir / "postings", dry_run=dry_run,
                                     days=days, password_fn=lambda account: "SECRET123")
        return rep, fetcher

    def opps(self):
        return self.conn.execute("SELECT * FROM opportunities ORDER BY id").fetchall()


class ReadOnlyTests(Base):
    def test_select_is_readonly(self):
        imap = FakeImap({5: FIXTURE.read_bytes()})
        self.run_alerts(imap)
        self.assertIn(("select", "INBOX", True), imap.calls)
        self.assertFalse([c for c in imap.calls if c[0] == "select" and c[2] is not True])
        for bad in ("store", "expunge", "append", "copy", "move", "delete"):
            self.assertNotIn(bad, imap.names())
            self.assertNotIn(f"uid:{bad}", imap.names())
        fetches = [c for c in imap.calls if c[:2] == ("uid", "fetch")]
        self.assertTrue(fetches)
        self.assertTrue(all("PEEK" in c[3] for c in fetches))      # BODY.PEEK leaves messages unread
        self.assertEqual(imap.calls[-1], ("logout",))

    def test_no_send_code_in_src_ast(self):
        """Code-level scan: no IMAP call that could change, send or delete mail, and every select is read-only."""
        def const_str(node):
            return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None

        problems, labeler_calls = [], []
        for path in (ROOT / "src" / "jobsearch").rglob("*.py"):
            tree = ast.parse(path.read_text())
            mail_module = path.name == "mail_alerts.py"
            sender_module = path == MAILER          # the one place allowed to send (approved draft, item C)
            for node in ast.walk(tree):
                where = f"{path.name}:{getattr(node, 'lineno', '?')}"
                if not sender_module and isinstance(node, ast.Import) and any(
                        a.name.split(".")[0] == "smtplib" for a in node.names):
                    problems.append(f"{where} import smtplib")
                if not sender_module and isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "smtplib":
                    problems.append(f"{where} from smtplib")
                if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
                    continue
                if path == LABELER and ast.unparse(node) in LABELER_CALLS:
                    labeler_calls.append(ast.unparse(node))
                    continue
                name, nargs = node.func.attr, len(node.args)
                if name in ("send_message", "sendmail") and not sender_module:
                    problems.append(f"{where} .{name}(")
                recv = ast.unparse(node.func.value).lower()
                if name in ("store", "expunge", "move", "delete"):
                    problems.append(f"{where} .{name}(")
                # list.append / dict.copy take 1 / 0 arguments; IMAP append takes 4, IMAP copy 2.
                if name == "append" and nargs >= 3:
                    problems.append(f"{where} .append( with {nargs} args")
                if name == "copy" and nargs >= 2:
                    problems.append(f"{where} .copy( with {nargs} args")
                if name == "uid":
                    cmd = const_str(node.args[0]) if node.args else None
                    if (cmd or "").lower() not in ("search", "fetch"):
                        problems.append(f"{where} .uid({ast.unparse(node.args[0]) if node.args else ''})")
                # Mail selects: every select in the mail module, or anywhere with a mailbox-name string or an
                # imap/mail receiver (tailor.select(base, ...) is not a mailbox).
                if name == "select" and (mail_module or "imap" in recv or "mail" in recv
                                         or (node.args and const_str(node.args[0]) is not None)):
                    ro = [k for k in node.keywords if k.arg == "readonly"]
                    if not (ro and isinstance(ro[0].value, ast.Constant) and ro[0].value.value is True):
                        problems.append(f"{where} .select( without readonly=True")
        self.assertEqual(problems, [])
        self.assertEqual(sorted(labeler_calls), sorted(LABELER_CALLS))      # each exactly once
        from jobsearch.agents import network_label
        self.assertEqual(network_label.LABEL, "Network")

    def test_no_send_code_in_src(self):
        bad = ["smtplib", "imap.store", "imap.expunge", "imap.append", '.uid("store"', ".uid('store'"]
        hits = []
        for path in (ROOT / "src" / "jobsearch").rglob("*.py"):
            text = path.read_text()
            hits += [f"{path.name}: {b}" for b in bad if b in text and not (path == MAILER and b == "smtplib")
                     and not (path == LABELER and b == '.uid("store"')]
        self.assertEqual(hits, [])


class ParseTests(unittest.TestCase):
    def test_parse_alert_fixture(self):
        posts = mail_alerts.parse_alert(FIXTURE.read_bytes())
        self.assertEqual([(p.title, p.org, p.location) for p in posts], [
            ("Robotics Research Intern", "Acme Robotics", "Berlin, Germany"),
            ("Computer Vision Intern", "Brightwater Labs", "London, England, United Kingdom"),
            ("Software Engineering Intern", "Nimbus Civic Tech", "Amsterdam, North Holland, Netherlands")])
        for p in posts:
            self.assertTrue(scout_fetch.is_linkedin(p.url))
            self.assertEqual(p.source, "alert")
            self.assertIsNone(p.lists_hint)
            self.assertNotIn("trackingId", p.url)                  # tracking parameters dropped
        self.assertEqual(posts[0].url, "https://www.linkedin.com/jobs/view/1111111111")

    def test_parse_garbage_is_empty(self):
        self.assertEqual(mail_alerts.parse_alert(b"not an email at all"), [])
        self.assertEqual(mail_alerts.parse_alert(no_jobs_email()), [])


class RunTests(Base):
    def test_linkedin_never_fetched(self):
        rep, f = self.run_alerts(FakeImap({5: FIXTURE.read_bytes()}))
        self.assertEqual(rep["jobs"], 3)
        self.assertTrue(f.seen)                                    # the ATS lookups did run
        self.assertFalse([u for u in f.seen if "linkedin" in u])

    def test_ats_match_replaces_url(self):
        rep, f = self.run_alerts(FakeImap({5: FIXTURE.read_bytes()}), FakeFetcher(GH_ROUTES))
        self.assertEqual(rep["ats_matched"], 1)
        self.assertEqual(rep["added"], 3)
        acme = self.conn.execute(
            "SELECT o.* FROM opportunities o JOIN organizations g ON g.id = o.org_id WHERE g.name = 'Acme Robotics'"
        ).fetchone()
        self.assertEqual(acme["url"], "https://boards.greenhouse.io/acmerobotics/jobs/4242")
        self.assertIn("robot perception lab", acme["posting_text"])
        self.assertEqual(acme["ats"], "greenhouse")
        self.assertEqual(acme["source"], "alert")
        others = [r for r in self.opps() if r["id"] != acme["id"]]
        self.assertTrue(all("linkedin.com/jobs/view/" in r["url"] for r in others))

    def test_title_match_rule(self):
        self.assertTrue(mail_alerts.titles_match("Robotics Perception Research Intern",
                                                 "Robotics Perception Research Intern Team"))      # 4/5 words
        self.assertTrue(mail_alerts.titles_match("Intern, Computer Vision", "computer vision intern"))
        self.assertFalse(mail_alerts.titles_match("Robotics Research Intern", "Senior Sales Manager"))
        # Overlap is measured against the larger title, and intern-ness must agree on both sides.
        self.assertFalse(mail_alerts.titles_match("Software Engineer Intern", "Software Engineer"))
        self.assertFalse(mail_alerts.titles_match("Machine Learning Engineer Intern", "Machine Learning Engineer"))
        self.assertFalse(mail_alerts.titles_match("Intern", "Marketing Intern"))
        self.assertFalse(mail_alerts.titles_match("Working Student Robotics", "Robotics Engineer"))

    def test_exact_title_beats_overlap(self):
        # Greenhouse has a close title first; Lever has the exact one: the exact one wins.
        routes = {GH_LIST: {"jobs": [{"id": 1, "title": "Robotics Perception Research Intern Team"}]},
                  "https://boards-api.greenhouse.io/v1/boards/acmerobotics/jobs/1": {"id": 1, "title": "x"},
                  "https://api.lever.co/v0/postings/acmerobotics": [
                      {"id": "l1", "text": "Robotics Perception Research Intern", "hostedUrl": "https://jobs.lever.co/acmerobotics/l1",
                       "descriptionPlain": "Lab internship."}]}
        p = scout_fetch.Posting(org="Acme Robotics", title="Robotics Perception Research Intern")
        hit = mail_alerts.find_on_ats(p, FakeFetcher(routes))
        self.assertEqual(hit.url, "https://jobs.lever.co/acmerobotics/l1")
        # With only the close title on offer, it is used.
        del routes["https://api.lever.co/v0/postings/acmerobotics"]
        routes["https://boards-api.greenhouse.io/v1/boards/acmerobotics/jobs/1"] = {
            "id": 1, "title": "Robotics Perception Research Intern Team",
            "absolute_url": "https://boards.greenhouse.io/acmerobotics/jobs/1", "content": "x"}
        hit = mail_alerts.find_on_ats(p, FakeFetcher(routes))
        self.assertEqual(hit.url, "https://boards.greenhouse.io/acmerobotics/jobs/1")

    def test_board_slugs(self):
        p = scout_fetch.Posting(org="Acme Robotics, Inc.", title="x")
        self.assertEqual(mail_alerts.board_slugs(p.org), ["acmerobotics", "acme-robotics"])
        self.assertEqual(mail_alerts.board_slugs("Nimbus"), ["nimbus"])

    def test_unparsed_email_counted(self):
        rep, _ = self.run_alerts(FakeImap({5: no_jobs_email(), 6: FIXTURE.read_bytes()}))
        self.assertEqual(rep["emails"], 2)
        self.assertEqual(rep["unparsed"], 1)
        self.assertEqual(rep["added"], 3)
        self.assertEqual(len(self.opps()), 3)

    def test_dedupe_across_emails(self):
        job = ("9999", "Robotics Research Intern", "Gamma Robotics", "Zurich, Switzerland")
        imap = FakeImap({5: alert_email([job]), 6: alert_email([job, ("8888", "ML Intern", "Delta AI", "Paris")])})
        rep, _ = self.run_alerts(imap)
        self.assertEqual(rep["added"], 2)
        self.assertEqual(len(self.opps()), 2)
        # A later run with the same job in a new email still adds nothing.
        imap.messages[7] = alert_email([job])
        rep, _ = self.run_alerts(imap)
        self.assertEqual(rep["added"], 0)
        self.assertEqual(len(self.opps()), 2)

    def test_dedupe_with_list_row(self):
        # The same job came from a public list first (same org/title/place): no second row.
        from jobsearch.agents import scout
        scout.save_posting(self.conn, scout_fetch.Posting(org="Gamma Robotics", title="Robotics Research Intern",
                                                          location="Zurich, Switzerland", url="https://jobs.example/g1",
                                                          source="list"),
                           postings_dir=self.dir / "postings", cfg=CFG)
        job = ("9999", "Robotics Research Intern", "Gamma Robotics", "Zurich, Switzerland")
        rep, _ = self.run_alerts(FakeImap({5: alert_email([job])}))
        self.assertEqual(rep["added"], 0)
        self.assertEqual(len(self.opps()), 1)

    def test_uid_state(self):
        imap = FakeImap({5: alert_email([("1", "ML Intern", "Delta AI", "Paris")]),
                         9: alert_email([("2", "CV Intern", "Echo Vision", "Berlin")])})
        self.run_alerts(imap)
        first = [c for c in imap.calls if c[:2] == ("uid", "search")]
        self.assertIn("SINCE", first[0])
        self.assertNotIn("UID", first[0])
        st = self.conn.execute("SELECT * FROM mail_state WHERE account = ?", (ACCOUNT,)).fetchone()
        self.assertEqual((st["last_uid"], st["uidvalidity"]), (9, 7))

        imap.calls.clear()
        rep, _ = self.run_alerts(imap)
        search = [c for c in imap.calls if c[:2] == ("uid", "search")][0]
        self.assertIn("UID", search)
        self.assertEqual(search[search.index("UID") + 1], "10:*")
        self.assertEqual(rep["emails"], 0)                     # "10:*" answered 9; it is not read again

        imap.calls.clear()
        imap.uidvalidity = 8                                    # mailbox rebuilt: UIDs mean nothing now
        self.run_alerts(imap)
        search = [c for c in imap.calls if c[:2] == ("uid", "search")][0]
        self.assertIn("SINCE", search)
        self.assertNotIn("UID", search)
        st = self.conn.execute("SELECT * FROM mail_state WHERE account = ?", (ACCOUNT,)).fetchone()
        self.assertEqual(st["uidvalidity"], 8)

    def test_dry_run_saves_nothing(self):
        imap = FakeImap({5: FIXTURE.read_bytes()})
        rep, f = self.run_alerts(imap, dry_run=True)
        self.assertEqual(rep["jobs"], 3)
        self.assertEqual(rep["added"], 0)
        self.assertEqual(self.opps(), [])
        self.assertIsNone(self.conn.execute("SELECT * FROM mail_state").fetchone())
        self.assertEqual(f.seen, [])


class PasswordTests(Base):
    def test_get_password_command(self):
        seen = {}

        def run(cmd, **kw):
            seen["cmd"], seen["kw"] = cmd, kw
            return mock.Mock(returncode=0, stdout="abcd efgh ijkl mnop\n", stderr="")
        self.assertEqual(mail_alerts.get_password(ACCOUNT, run=run), "abcd efgh ijkl mnop")
        self.assertEqual(seen["cmd"], ["security", "find-generic-password", "-s", "jobsearch-gmail",
                                       "-a", ACCOUNT, "-w"])
        self.assertTrue(seen["kw"].get("capture_output"))     # never echoed to the terminal

    def test_no_password_message(self):
        run = lambda cmd, **kw: mock.Mock(returncode=44, stdout="",
                                          stderr="security: SecKeychainSearchCopyNext: not found")
        with self.assertRaises(mail_alerts.NoPassword) as cm:
            mail_alerts.get_password(ACCOUNT, run=run)
        self.assertIn("jobsearch.keys gmail" if keys.WINDOWS else "security add-generic-password -s jobsearch-gmail", str(cm.exception))
        self.assertIn(ACCOUNT, str(cm.exception))

    def test_security_binary_missing(self):
        def run(cmd, **kw):
            raise FileNotFoundError("security")
        with self.assertRaises(mail_alerts.NoPassword):
            mail_alerts.get_password(ACCOUNT, run=run)

    def test_login_failure_hides_password(self):
        imap = FakeImap({5: FIXTURE.read_bytes()}, login_error=imaplib.IMAP4.error("bad creds for SECRET123"))
        with self.assertRaises(mail_alerts.LoginFailed) as cm:
            self.run_alerts(imap)
        e = cm.exception
        self.assertIn("Gmail login failed", str(e))
        self.assertIsNone(e.__cause__)
        self.assertTrue(e.__suppress_context__)
        self.assertNotIn("SECRET123", "".join(traceback.format_exception(type(e), e, e.__traceback__)))
        self.assertIn(("logout",), imap.calls)
        self.assertNotIn("select", imap.names())

    def test_network_error_during_login_is_plain(self):
        imap = FakeImap(login_error=TimeoutError("timed out"))
        with self.assertRaises(mail_alerts.MailError) as cm:
            self.run_alerts(imap)
        self.assertIn("TimeoutError", str(cm.exception))
        self.assertIn(("logout",), imap.calls)

    def test_malformed_server_answer_is_mail_error(self):
        imap = FakeImap({5: FIXTURE.read_bytes()})
        imap.uid = lambda command, *args: ("OK", [b"5 abc"])     # non-numeric UID in the SEARCH answer
        with self.assertRaises(mail_alerts.MailError) as cm:
            self.run_alerts(imap)
        self.assertIn("unexpected answer (ValueError)", str(cm.exception))
        self.assertIsNone(cm.exception.__cause__)
        imap = FakeImap({5: FIXTURE.read_bytes()})
        imap.status = lambda mailbox, names: ("OK", None)          # no data at all
        with self.assertRaises(mail_alerts.MailError):
            self.run_alerts(imap)

    def test_connection_error_is_plain(self):
        def factory():
            raise OSError("network down")
        with self.assertRaises(mail_alerts.MailError) as cm:
            mail_alerts.run_alerts(self.conn, ACCOUNT, PROFILE, CFG, imap_factory=factory, fetcher=FakeFetcher(),
                                   postings_dir=self.dir, dry_run=False, password_fn=lambda a: "SECRET123")
        self.assertNotIn("SECRET123", str(cm.exception))


class CliTests(Base):
    """scout alerts / scout refresh through cli.main, with Keychain and IMAP replaced."""

    def setUp(self):
        super().setUp()
        self.profile = self.dir / "scout.yaml"
        self.write_profile(CLI_ACCOUNT)
        self.patches = [mock.patch.dict(settings["scout"], {"profile": str(self.profile),
                                                            "postings_dir": str(self.dir / "postings"),
                                                            "watch": str(self.dir / "watch.yaml"),
                                                            "list_sources": []}),
                        mock.patch.object(scout_fetch, "Fetcher", side_effect=lambda *a, **k: FakeFetcher())]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        super().tearDown()

    def write_profile(self, address):
        base = (ROOT / "config" / "scout.example.yaml").read_text()
        base = re.sub(r"(?m)^(gmail_address|alert_senders):.*\n", "", base)
        self.profile.write_text(base + f'gmail_address: "{address}"\nalert_senders: [jobalerts-noreply@linkedin.com]\n')

    def run_cli(self, *args, imap=None, password="SECRET123", no_password=False):
        def get_password(account, run=None):
            if no_password:
                raise mail_alerts.NoPassword(mail_alerts.no_password_message(account))
            return password
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(mail_alerts, "get_password", side_effect=get_password), \
                mock.patch.object(mail_alerts, "connect_gmail", side_effect=lambda: imap or FakeImap()), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["--db", str(self.dir / "t.db"), *args])
        return code, out.getvalue() + err.getvalue()

    def test_cli_alerts_saves(self):
        code, out = self.run_cli("scout", "alerts", imap=FakeImap({5: FIXTURE.read_bytes()}))
        self.assertEqual(code, 0)
        self.assertIn("emails 1", out)
        self.assertIn("added 3", out)
        self.assertNotIn("SECRET123", out)

    def test_cli_login_failure_hides_password(self):
        imap = FakeImap(login_error=imaplib.IMAP4.error("bad creds for SECRET123"))
        code, out = self.run_cli("scout", "alerts", imap=imap)
        self.assertEqual(code, 1)
        self.assertIn("Gmail login failed", out)
        self.assertNotIn("SECRET123", out)
        self.assertNotIn("Traceback", out)

    def test_cli_no_password(self):
        code, out = self.run_cli("scout", "alerts", no_password=True)
        self.assertEqual(code, 1)
        self.assertIn("jobsearch.keys gmail" if keys.WINDOWS else "security add-generic-password -s jobsearch-gmail -a tester@example.org -w", out)
        self.assertEqual(len(out.strip().splitlines()), 1)

    def test_cli_empty_address(self):
        for address in ("", "you@example.com"):                # unset, or the example placeholder
            self.write_profile(address)
            with mock.patch.object(mail_alerts, "run_alerts") as run:
                code, out = self.run_cli("scout", "alerts")
            self.assertEqual(code, 1)
            self.assertIn("gmail_address", out)
            self.assertEqual(len(out.strip().splitlines()), 1)
            run.assert_not_called()

    def test_refresh_runs_alerts_after_lists(self):
        code, out = self.run_cli("scout", "refresh", imap=FakeImap({5: FIXTURE.read_bytes()}))
        self.assertEqual(code, 0)
        lines = out.splitlines()
        alerts = next(i for i, ln in enumerate(lines) if ln.startswith("Gmail alerts"))
        text = next(i for i, ln in enumerate(lines) if ln.startswith("Posting text"))
        self.assertLess(alerts, text)
        self.assertIn("No pages watched yet", out)

    def test_refresh_continues_without_password(self):
        code, out = self.run_cli("scout", "refresh", no_password=True)
        self.assertEqual(code, 0)
        self.assertEqual(len([ln for ln in out.splitlines() if "No Gmail app password" in ln]), 1)
        self.assertIn("Posting text", out)
        self.assertIn("No pages watched yet", out)

    def test_refresh_continues_on_malformed_answer(self):
        imap = FakeImap({5: FIXTURE.read_bytes()})
        imap.uid = lambda command, *args: ("OK", [b"x"])
        code, out = self.run_cli("scout", "refresh", imap=imap)
        self.assertEqual(code, 0)
        self.assertEqual(len([ln for ln in out.splitlines() if "unexpected answer" in ln]), 1)
        self.assertNotIn("Traceback", out)
        self.assertIn("Posting text", out)

    def test_refresh_continues_without_address(self):
        self.write_profile("")
        code, out = self.run_cli("scout", "refresh")
        self.assertEqual(code, 0)
        self.assertEqual(len([ln for ln in out.splitlines() if "gmail_address" in ln]), 1)
        self.assertIn("Posting text", out)


if __name__ == "__main__":
    unittest.main()
