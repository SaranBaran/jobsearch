"""find_email / look_for_email (C2 task 3): only fixed URLs already stored for the person, never LinkedIn,
only an address in the person's own block (or on a page that is theirs alone). Fake fetcher, no network."""
import json
import tempfile
import unittest
from pathlib import Path

from jobsearch import db, tracker
from jobsearch.agents import people, people_pages

TEAM = """<html><head><title>Our team</title></head><body>
<h3>Ada Lovelace</h3><p>Professor</p><a href="mailto:ada@example.org">email</a>
<h3>Bob Babbage</h3><p>Postdoc</p><a href="mailto:bob@example.org">email</a>
<h3>Cy Turing</h3><p>Student</p>
</body></html>"""
OWN = """<html><head><title>Dana Scully - Home</title></head><body><h1>Dana Scully</h1>
<p>Write me: <a href="mailto:dana@example.org">here</a></p></body></html>"""


class FakeFetcher:
    def __init__(self, pages):
        self.pages, self.calls = pages, []

    def get_text(self, url):
        self.calls.append(url)
        if url not in self.pages:
            raise OSError("down")
        return self.pages[url]


class FindEmail(unittest.TestCase):
    def test_own_block_on_team_page(self):
        f = FakeFetcher({"https://example.org/team": TEAM})
        self.assertEqual(people_pages.find_email(f, ["https://example.org/team"], "Bob Babbage"), "bob@example.org")

    def test_neighbour_address_not_taken(self):
        # Cy Turing has no address of their own; the next block's/previous block's address must not count.
        f = FakeFetcher({"https://example.org/team": TEAM})
        self.assertIsNone(people_pages.find_email(f, ["https://example.org/team"], "Cy Turing"))

    def test_page_that_is_theirs(self):
        f = FakeFetcher({"https://example.org/~dana": OWN})
        self.assertEqual(people_pages.find_email(f, ["https://example.org/~dana"], "Dana Scully"), "dana@example.org")

    def test_other_persons_page_not_taken(self):
        f = FakeFetcher({"https://example.org/~dana": OWN})
        self.assertIsNone(people_pages.find_email(f, ["https://example.org/~dana"], "Eve Other"))

    def test_never_fetches_linkedin_or_non_http(self):
        f = FakeFetcher({})
        urls = ["https://www.linkedin.com/in/x", "https://lnkd.in/abc", "ftp://example.org/a", "", "mailto:a@b.org"]
        self.assertIsNone(people_pages.find_email(f, urls, "Bob Babbage"))
        self.assertEqual(f.calls, [])

    def test_fetch_error_skipped_next_url_used(self):
        f = FakeFetcher({"https://example.org/team": TEAM})
        got = people_pages.find_email(f, ["https://example.org/gone", "https://example.org/team"], "Ada Lovelace")
        self.assertEqual(got, "ada@example.org")


class NotTheirs(unittest.TestCase):
    def find(self, html, name):
        return people_pages.find_email(FakeFetcher({"https://example.org/t": html}), ["https://example.org/t"], name)

    def test_one_word_heading_ends_block(self):
        html = ("<h3>Ada Lovelace</h3><a href='mailto:ada@x.org'>e</a><h3>Cy Turing</h3><p>Student</p>"
                "<h2>Contact</h2><p>Questions: lab-admin@x.org</p>")
        self.assertIsNone(self.find(html, "Cy Turing"))
        self.assertEqual(self.find(html, "Ada Lovelace"), "ada@x.org")

    def test_colleague_address_in_text_not_taken(self):
        html = "<h3>Cy Turing</h3><p>Student</p><p>Ada Lovelace (PI) ada@x.org</p>"
        self.assertIsNone(self.find(html, "Cy Turing"))

    def test_colleague_mailto_after_colleague_text_not_taken(self):
        html = "<h3>Cy Turing</h3><p>Student</p><p>Supervisor: Ada Lovelace</p><a href='mailto:ada@x.org'>mail</a>"
        self.assertIsNone(self.find(html, "Cy Turing"))

    def test_own_address_in_crowded_text_taken(self):
        html = "<h3>Cy Turing</h3><p>Student of Ada Lovelace, cy.turing@x.org</p>"
        self.assertEqual(self.find(html, "Cy Turing"), "cy.turing@x.org")


class FinalFixes(unittest.TestCase):
    """C2 final review I3 (the mailto's own link text names someone else) and M5 (own name in own text is not
    a crowd; a crowded block needs the last name in the address)."""

    def find(self, html, name):
        return people_pages.find_email(FakeFetcher({"https://example.org/t": html}), ["https://example.org/t"], name)

    def test_mailto_link_text_names_someone_else(self):
        html = "<h3>Cy Turing</h3><p>Student. Advisor: <a href='mailto:ada@x.org'>Ada Lovelace</a></p>"
        self.assertIsNone(self.find(html, "Cy Turing"))

    def test_mailto_link_text_is_own_name(self):
        html = "<h3>Cy Turing</h3><p>Student. Mail: <a href='mailto:ct42@x.org'>Cy Turing</a></p>"
        self.assertEqual(self.find(html, "Cy Turing"), "ct42@x.org")

    def test_own_name_in_own_text_with_own_address(self):
        html = "<h3>Cy Turing</h3><p>Cy Turing, office 3, cy@x.org</p>"
        self.assertEqual(self.find(html, "Cy Turing"), "cy@x.org")

    def test_crowded_first_name_only_not_enough(self):
        html = "<h3>Ada Smith</h3><p>Student</p><p>Ada Lovelace (PI) ada@x.org</p>"
        self.assertIsNone(self.find(html, "Ada Smith"))


class LookForEmail(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = db.connect(str(Path(self.tmp.name) / "t.db"))
        db.migrate(self.conn)
        org = tracker.get_or_create_org(self.conn, "Org A", in_tracker=0)
        ev = [{"signal": "paper", "quote": "x", "url": "https://www.linkedin.com/in/bob"},
              {"signal": "paper", "quote": "y", "url": "https://example.org/team"}]
        self.pid = tracker.upsert_person(self.conn, "Bob Babbage", org, in_tracker=0,
                                         found_url="https://example.org/team", evidence_json=json.dumps(ev))
        self.conn.commit()

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_saves_found_email_and_fetches_each_url_once(self):
        f = FakeFetcher({"https://example.org/team": TEAM})
        self.assertEqual(people.look_for_email(self.conn, self.pid, f), "bob@example.org")
        self.assertEqual(self.conn.execute("SELECT email FROM people WHERE id=?", (self.pid,)).fetchone()[0],
                         "bob@example.org")
        self.assertEqual(f.calls, ["https://example.org/team"])      # linkedin evidence skipped, no repeat

    def test_found_clears_linkedin_state_and_saves_by_id(self):
        self.conn.execute("UPDATE people SET li_request_at='2027-01-01', li_accepted_at='2027-01-02', "
                          "li_message_path='x.txt' WHERE id=?", (self.pid,))
        self.conn.commit()
        f = FakeFetcher({"https://example.org/team": TEAM})
        self.assertEqual(people.look_for_email(self.conn, self.pid, f), "bob@example.org")
        row = self.conn.execute("SELECT email, li_request_at, li_accepted_at, li_message_path FROM people WHERE id=?",
                                (self.pid,)).fetchone()
        self.assertEqual(tuple(row), ("bob@example.org", None, None, None))

    def test_nothing_found_saves_nothing(self):
        f = FakeFetcher({"https://example.org/team": "<html><body><h3>Zed Zed</h3></body></html>"})
        self.assertIsNone(people.look_for_email(self.conn, self.pid, f))
        self.assertIsNone(self.conn.execute("SELECT email FROM people WHERE id=?", (self.pid,)).fetchone()[0])


if __name__ == "__main__":
    unittest.main()
