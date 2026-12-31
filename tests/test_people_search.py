"""People search through the Tavily API (rule 2 exception, 2026-12-28): only on a click, LinkedIn links shown,
LinkedIn itself never opened. No network and no Keychain here: the HTTP call and the key are fakes."""
import json
import unittest

from jobsearch import db, tracker
from jobsearch.agents import people, people_search as ps
from tests.test_web_c import WebBase

KEY = "tvly-test-key-123"


def hit(title, url, content=""):
    return {"title": title, "url": url, "content": content, "score": 0.9}


class FakeHTTP:
    """Records each request; answers from a list of result lists (one per call)."""
    def __init__(self, answers, status=200):
        self.answers, self.status, self.calls = list(answers), status, []

    def __call__(self, url, body, headers, timeout):
        self.calls.append({"url": url, "body": json.loads(body), "headers": headers})
        if self.status != 200:
            raise ps.SearchError(f"HTTP {self.status}")
        return {"results": self.answers.pop(0) if self.answers else []}


class Parse(unittest.TestCase):
    def test_title_split_into_name_and_headline(self):
        h = ps.parse_hit(hit("Alex Example - Camera Software Engineer - Lumen Optics | LinkedIn",
                             "https://www.linkedin.com/in/alex-example"))
        self.assertEqual((h.name, h.headline), ("Alex Example", "Camera Software Engineer - Lumen Optics"))

    def test_en_dash_and_no_headline(self):
        self.assertEqual(ps.parse_hit(hit("Ada Lovelace – Lumen Optics | LinkedIn", "https://linkedin.com/in/ada")).name,
                         "Ada Lovelace")
        self.assertEqual(ps.parse_hit(hit("Ada Lovelace | LinkedIn", "https://linkedin.com/in/ada")).headline, "")

    def test_non_profile_urls_dropped(self):
        for u in ("https://www.linkedin.com/company/lumen-optics", "https://www.linkedin.com/posts/x",
                  "https://example.org/in/alex", "javascript:alert(1)"):
            self.assertIsNone(ps.parse_hit(hit("Alex Example - Engineer", u)))

    def test_url_as_title_and_trailing_linkedin(self):
        self.assertIsNone(ps.parse_hit(hit("https://www.linkedin.com/in/x", "https://www.linkedin.com/in/x")))
        h = ps.parse_hit(hit("Julian Example - VP of Software | Ex-Amazon - LinkedIn", "https://www.linkedin.com/in/j"))
        self.assertEqual(h.headline, "VP of Software | Ex-Amazon")

    def test_junk_names_dropped(self):
        self.assertIsNone(ps.parse_hit(hit("LinkedIn", "https://www.linkedin.com/in/x")))
        self.assertIsNone(ps.parse_hit(hit("", "https://www.linkedin.com/in/x")))


class Find(unittest.TestCase):
    def test_three_searches_tagged_and_filtered_to_org(self):
        http = FakeHTTP([
            [hit("Lead Person - Head of Camera Software - Lumen Optics | LinkedIn", "https://www.linkedin.com/in/lead")],
            [hit("Alex Example - Camera Software Engineer - Lumen Optics | LinkedIn", "https://www.linkedin.com/in/alex"),
             hit("Other Company Guy - Engineer - Acme | LinkedIn", "https://www.linkedin.com/in/acme")],
            [hit("Alum Person - Optics - Lumen Optics | LinkedIn", "https://www.linkedin.com/in/alum",
                 "Brown University"),
             hit("Alex Example - Camera Software Engineer - Lumen Optics | LinkedIn", "https://www.linkedin.com/in/alex")],
        ])
        hits = ps.find_people("Lumen Optics", "Camera Software Intern Summer 2027", key_fn=lambda: KEY, http=http)
        self.assertEqual([(h.kind, h.name) for h in hits],
                         [("lead", "Lead Person"), ("team", "Alex Example"), ("alum", "Alum Person")])
        self.assertEqual(len(http.calls), 3)
        c = http.calls[0]
        self.assertEqual(c["url"], "https://api.tavily.com/search")
        self.assertEqual(c["headers"]["Authorization"], f"Bearer {KEY}")
        self.assertEqual(c["body"]["include_domains"], ["linkedin.com"])
        self.assertEqual(c["body"]["search_depth"], "basic")
        self.assertIn('"Lumen Optics"', c["body"]["query"])
        self.assertIn('"Brown University"', http.calls[2]["body"]["query"])

    def test_no_team_words_skips_team_search(self):
        http = FakeHTTP([[], []])
        ps.find_people("Lab X", "Intern", key_fn=lambda: KEY, http=http)
        self.assertEqual(len(http.calls), 2)

    def test_no_key_raises_clear_error_without_calling(self):
        http = FakeHTTP([])

        def no_key():
            raise ps.NoKey("no key")
        with self.assertRaises(ps.NoKey):
            ps.find_people("Lumen Optics", "Camera Software Intern", key_fn=no_key, http=http)
        self.assertEqual(http.calls, [])

    def test_errors_never_carry_the_key(self):
        http = FakeHTTP([], status=401)
        with self.assertRaises(ps.SearchError) as e:
            ps.find_people("Lumen Optics", "Camera Software Intern", key_fn=lambda: KEY, http=http)
        self.assertNotIn(KEY, str(e.exception))


class Store(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        db.migrate(self.conn)
        org = tracker.get_or_create_org(self.conn, "Lumen Optics", in_tracker=0)
        self.opp = tracker.add_opportunity(self.conn, org, "Camera Software Intern")

    def test_save_and_list_hits_replaces_old(self):
        h1 = ps.Hit("lead", "Lead Person", "Head", "https://www.linkedin.com/in/lead")
        h2 = ps.Hit("team", "Alex Example", "Engineer", "https://www.linkedin.com/in/alex")
        ps.save_hits(self.conn, self.opp, [h1, h2], "2026-12-28")
        self.assertEqual([r["name"] for r in ps.hits_for(self.conn, self.opp)], ["Lead Person", "Alex Example"])
        ps.save_hits(self.conn, self.opp, [h2], "2026-12-29")
        self.assertEqual([r["name"] for r in ps.hits_for(self.conn, self.opp)], ["Alex Example"])


class Web(WebBase):
    def client_with(self, search):
        from fastapi.testclient import TestClient
        from jobsearch.web.app import create_app
        app = create_app(self.db_path, draft_kw=self.kw, people_cfg=self.cfg_for_web(), today=lambda: self.day(),
                         reply_check=self.reply, allowed_hosts=("testserver",), people_search=search,
                         discover=lambda conn, org: None)
        return TestClient(app, follow_redirects=False)

    def cfg_for_web(self):
        from tests.test_people_score import CFG
        return CFG

    def day(self):
        from tests.test_people_today import DAY1
        return DAY1

    def empty_org_job(self):
        org = tracker.get_or_create_org(self.conn, "Lumen Optics", in_tracker=0)
        opp = tracker.add_opportunity(self.conn, org, "Camera Software Intern", lists="summer")
        self.conn.commit()
        return opp

    def test_dive_with_nobody_runs_search_and_suggests_at_top(self):
        calls = []

        def search(org, title):
            calls.append((org, title))
            return [ps.Hit("team", "Alex Example", "Camera Software Engineer", "https://www.linkedin.com/in/alex")]
        opp = self.empty_org_job()
        c = self.client_with(search)
        c.post(f"/scout/{opp}/applied")
        r = c.post(f"/scout/{opp}/dive")
        self.assertEqual(calls, [("Lumen Optics", "Camera Software Intern")])
        loc = r.headers["location"]
        self.assertTrue(loc.startswith(f"/jobs/{opp}?"), loc)
        page = c.get(loc).text
        top = page.split("<table>")[0]                        # (the job page has no table)
        self.assertIn("Alex Example", top)
        self.assertIn("https://www.linkedin.com/in/alex", top)
        self.assertIn("Use this person", top)
        self.assertNotIn("Recruiters", top)                   # Google links only as a backup
        self.assertNotIn(f"/scout/{opp}/search-people", page)  # no separate search button any more
        self.assertIsNone(self.conn.execute("SELECT id FROM people WHERE name='Alex Example'").fetchone())

    def test_dive_with_known_person_does_not_search(self):
        calls = []
        c = self.client_with(lambda o, t: calls.append(1) or [])
        c.post(f"/scout/{self.opp}/applied")
        c.post(f"/scout/{self.opp}/dive")                     # Org A has people in the pool
        self.assertEqual(calls, [])
        self.assertIsNotNone(self.conn.execute("SELECT id FROM daily_picks WHERE purpose='dive'").fetchone())

    def test_search_finds_nobody_shows_google_links(self):
        opp = self.empty_org_job()
        c = self.client_with(lambda o, t: [])
        c.post(f"/scout/{opp}/applied")
        page = c.get(c.post(f"/scout/{opp}/dive").headers["location"]).text
        self.assertIn("Brown alumni", page.split("<table>")[0])

    def test_no_key_message_and_google_links(self):
        def search(org, title):
            raise ps.NoKey("Add your Tavily key first")
        opp = self.empty_org_job()
        c = self.client_with(search)
        c.post(f"/scout/{opp}/applied")
        page = c.get(c.post(f"/scout/{opp}/dive").headers["location"]).text
        top = page.split("<table>")[0]
        self.assertIn("Tavily", top)
        self.assertIn("Brown alumni", top)

    def test_unapplied_job_never_searches(self):
        calls = []
        opp = self.empty_org_job()
        c = self.client_with(lambda o, t: calls.append(1) or [])
        c.post(f"/scout/{opp}/dive")
        self.assertEqual(calls, [])

    def test_use_this_person_adds_and_drafts(self):
        c = self.client_with(lambda o, t: [])
        c.post(f"/scout/{self.opp}/applied")
        c.post(f"/scout/{self.opp}/add-person", data={"name": "Alex Example", "role": "Camera Software Engineer",
                                                      "url": "https://www.linkedin.com/in/alex"})
        p = self.conn.execute("SELECT * FROM people WHERE name='Alex Example'").fetchone()
        self.assertEqual(p["profile_url"], "https://www.linkedin.com/in/alex")
        self.assertEqual(self.conn.execute("SELECT person_id FROM daily_picks WHERE purpose='dive'").fetchone()[0],
                         p["id"])


if __name__ == "__main__":
    unittest.main()


class WhyAndOrder(unittest.TestCase):
    POSTING = "Camera Software Intern. You will join the software team building camera software and image processing."

    def w(self, kind, headline):
        return ps.why(ps.Hit(kind, "X Y", headline, "https://www.linkedin.com/in/x"), "Lumen Optics",
                      "Camera Software Intern Summer 2027", self.POSTING)

    def test_same_team_first(self):
        rank, text = self.w("lead", "Camera Software")
        self.assertEqual(rank, 0)
        self.assertIn("Camera Software", text)
        self.assertTrue(text.endswith("."))

    def test_manager_in_matching_area(self):
        rank, text = self.w("lead", "VP of Software | Ex-Amazon")
        self.assertEqual(rank, 1)
        self.assertIn("software", text.lower())

    def test_the_alumni_search_alone_proves_nothing(self):
        rank, text = self.w("alum", "Optical Engineer")
        self.assertEqual(rank, 3)
        self.assertNotIn("Brown", text)

    def test_other_lead_and_executives_last(self):
        self.assertEqual(self.w("lead", "Manager, Process Engineer")[0], 3)
        rank, text = self.w("lead", "Co-Founder and CEO")
        self.assertEqual(rank, 4)
        self.assertIn("senior", text.lower())
        self.assertEqual(self.w("lead", "CTO")[0], 4)

    def test_one_sentence(self):
        for k, h in (("lead", "Camera Software"), ("lead", "CTO"), ("alum", ""), ("team", "")):
            text = self.w(k, h)[1]
            self.assertEqual(text.count(". "), 0, text)

    def test_suggestions_merge_same_name_and_sort(self):
        rows = [{"kind": "lead", "name": "Pat Founder", "headline": "Co-Founder and CEO", "url": "https://www.linkedin.com/in/rob"},
                {"kind": "lead", "name": "Alex Example", "headline": "Camera Software", "url": "https://www.linkedin.com/in/a1"},
                {"kind": "team", "name": "Alex  example", "headline": "Camera Software", "url": "https://www.linkedin.com/in/a2"}]
        out = ps.suggestions(rows, "Lumen Optics", "Camera Software Intern", self.POSTING)
        self.assertEqual([s["name"] for s in out], ["Alex Example", "Pat Founder"])
        self.assertEqual(out[0]["url"], "https://www.linkedin.com/in/a1")
        self.assertEqual(out[0]["other_urls"], ["https://www.linkedin.com/in/a2"])
        self.assertTrue(out[0]["why"])


class GenericWords(unittest.TestCase):
    def test_generic_title_words_do_not_count_as_a_match(self):
        rank, _ = ps.why(ps.Hit("lead", "H Z", "VP Module Technology", "https://www.linkedin.com/in/h"), "Lumen Optics",
                         "Camera Software Intern", "metasurface technology for camera software")
        self.assertEqual(rank, 3)


class WentToBrown(unittest.TestCase):
    """Who counts as a Brown alum: only someone whose own profile text says they studied at Brown University."""
    STUDIED = ["Education: Brown University · Location: Berlin", "Experience: Lumen Optics · Education: Brown University · 500+ connections",
               "I'm a senior at Brown University studying Computer Science", "She studied Applied Math at Brown University", "graduated from Brown University in 2019",
               "B.A. in Computer Science from Brown University", "PhD candidate at Brown University", "Proud Brown University alumna",
               "Brown University, Bachelor of Science", "Brown University '21", "Master's degree in Data Science from Brown University",
               "MBA from Example School. Sc.B., Brown University", "Student at Brown University"]
    NOT_CLEAR = ["Professor of Physics at Brown University", "Senior Engineer at Brown University", "Director of Student Affairs at Brown University",
                 "Brown University", "Gave a talk at Brown University"]
    NOT_AT_ALL = ["Engineer at Lumen Optics", "Nurse at Brown University Health", "Education: Example College ## People also viewed Bo Example Education: Brown University",
                  "Works with optics. Brown University graduates win a prize Liked by Pat Brown", "Pat Brown University Recruiter at Lumen Optics", "Brown Brothers", "Studied brown bears at Example University",
                  "Others named Pat Brown: Pat Brown, student at Brown University"]

    def texts(self, snippet, kind="alum", name="Pat Brown"):
        h = ps.Hit(kind, name, "Designer", "https://www.linkedin.com/in/pat", snippet)
        rank, a = ps.why(h, "Lumen Optics", "Camera Software Intern", "camera software team")
        return rank, a, ps.worth_knowing([h], "Lumen Optics", ["graphics"])[0]["why"]

    def test_profiles_that_say_they_studied_there(self):
        for s in self.STUDIED:
            rank, a, b = self.texts(s, kind="lead")
            self.assertEqual(rank, 2, s)
            for text in (a, b):
                self.assertIn("studied at Brown University", text, s)

    def test_brown_on_the_profile_is_not_called_an_alum(self):
        for s in self.NOT_CLEAR:
            rank, a, b = self.texts(s)
            self.assertEqual(rank, 3, s)
            for text in (a, b):
                self.assertIn("not clear they studied there", text, s)

    def test_a_last_name_a_hospital_and_other_people_never_count(self):
        for s in self.NOT_AT_ALL:
            rank, a, b = self.texts(s)
            self.assertEqual(rank, 3, s)
            for text in (a, b):
                self.assertNotIn("Brown", text, s)

    def test_the_message_and_the_saved_link_follow_the_same_rule(self):
        cfg = {"warm": {"brown": {"weight": 0.6, "keywords": ["Brown University"], "studied_only": True}}}
        found = lambda s: [e["signal"] for e in people.find_evidence(people.own_text(s, "Pat Brown"), None, [], cfg)]
        for s in self.STUDIED:
            self.assertEqual(found(s), ["brown"], s)
        for s in self.NOT_CLEAR + self.NOT_AT_ALL:
            self.assertEqual(found(s), [], s)


class BrownFromSnippet(unittest.TestCase):
    POSTING = "camera software team"

    def test_snippet_kept_and_brown_named_in_why(self):
        http = FakeHTTP([[hit("Alex Example - Camera Software @Lumen Optics | LinkedIn", "https://www.linkedin.com/in/alex",
                              "Hi! I'm a senior at Brown University studying Computer Science")], [], []])
        h = ps.find_people("Lumen Optics", "Camera Software Intern", key_fn=lambda: KEY, http=http)[0]
        self.assertIn("Brown University", h.snippet)
        rank, text = ps.why(h, "Lumen Optics", "Camera Software Intern", self.POSTING)
        self.assertEqual(rank, 0)
        self.assertIn("Brown", text)

    def test_brown_moves_a_plain_person_up_to_alum_level(self):
        h = ps.Hit("lead", "P Q", "Manager, Process Engineer", "https://www.linkedin.com/in/p",
                   "Education: Brown University")
        rank, text = ps.why(h, "Lumen Optics", "Camera Software Intern", self.POSTING)
        self.assertEqual(rank, 2)
        self.assertIn("Brown", text)

    def test_add_person_uses_stored_snippet_as_evidence(self):
        conn = db.connect(":memory:")
        db.migrate(conn)
        org = tracker.get_or_create_org(conn, "Lumen Optics", in_tracker=0)
        opp = tracker.add_opportunity(conn, org, "Camera Software Intern")
        url = "https://www.linkedin.com/in/alex"
        ps.save_hits(conn, opp, [ps.Hit("team", "Alex Example", "Camera Software", url,
                                        "senior at Brown University studying Computer Science")], "2026-12-28")
        from tests.test_dive import DCFG
        pid = people.add_found_person(conn, opp, "Alex Example", "Camera Software", url, DCFG)
        p = conn.execute("SELECT * FROM people WHERE id=?", (pid,)).fetchone()
        self.assertIn("Brown University", (p["pasted_text"] or "") + (p["evidence_json"] or ""))
