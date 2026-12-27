"""Fixes from the stage 5b final review: each test reproduces one finding."""
import json
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

from jobsearch import db, tracker
from jobsearch.agents import outreach, people
from jobsearch.agents.people_openalex import Candidate
from tests.test_people_pool import DISC_CFG, PoolBase, TEAM_URL
from tests.test_people_score import CFG, SCOUT_CFG, SCOUT_PROFILE
from tests.test_people_sources import make_fetcher
from tests.test_people_today import DAY1, TodayBase


class I1SamePersonTwice(PoolBase):
    def test_middle_initial_matches(self):
        self.assertTrue(people.same_person("Ada M. Lopez", "Ada Lopez"))
        self.assertTrue(people.same_person("Ada Maria Lopez", "A. Lopez"))
        self.assertFalse(people.same_person("Ada Lopez", "Ben Lopez"))

    def test_openalex_institution_name_maps_to_configured_org(self):
        cfg = {**DISC_CFG, "orgs": [{"name": "Example Vision Lab", "team_pages": [],
                                     "openalex_name": "Example University"}]}
        people.discover(self.conn, make_fetcher(), cfg, sources={"openalex"}, scout_profile=SCOUT_PROFILE,
                        scout_cfg=SCOUT_CFG, today=date(2026, 12, 24))
        org = self.conn.execute("""SELECT o.name FROM people p JOIN organizations o ON o.id = p.org_id
                                   WHERE p.name = 'Ana First'""").fetchone()[0]
        self.assertEqual(org, "Example Vision Lab")
        n = self.conn.execute("""SELECT count(*) FROM people p JOIN organizations o ON o.id = p.org_id
                                 WHERE o.name = 'Example University'""").fetchone()[0]
        self.assertEqual(n, 0)


class I5NoWarmFromTitles(PoolBase):
    def test_title_keywords_are_not_warm_evidence(self):
        pid, _ = people.add_candidate(self.conn, Candidate("Lee Senior", "Lab", found_via="openalex",
                                                           bio="Example High School students and robots",
                                                           paper_title="Example High School students and robots"),
                                      DISC_CFG, scout_profile=SCOUT_PROFILE, scout_cfg=SCOUT_CFG)
        sig = [e["signal"] for e in json.loads(self.conn.execute("SELECT evidence_json FROM people WHERE id=?",
                                                                 (pid,)).fetchone()[0])]
        self.assertNotIn("alma_mater", sig)
        self.assertIn("paper", sig)


class I4UserAddsClaimRows(TodayBase):
    def test_web_form_add_makes_pool_row_a_contact(self):
        from fastapi.testclient import TestClient
        from jobsearch.web.app import create_app
        self.conn.commit()
        c = TestClient(create_app(self.db_path, draft_kw=self.kw, people_cfg=CFG, today=lambda: DAY1,
                                         allowed_hosts=("testserver",)))
        c.post("/people", data={"name": "Ada A1", "org": "Org A"})
        self.assertIn("Ada A1", [r["name"] for r in tracker.list_people(self.conn)])
        row = self.conn.execute("SELECT pool FROM people WHERE id=?", (self.ids["Ada A1"],)).fetchone()
        self.assertIsNone(row["pool"])

    def test_scout_posting_makes_org_visible(self):
        from jobsearch.agents import scout
        from jobsearch.agents.scout_fetch import Posting
        from jobsearch.config import settings
        with mock.patch.object(scout, "write_posting_file"):
            scout.save_posting(self.conn, Posting(org="Org A", title="Intern", text="Summer 2027 intern"),
                               cfg=settings.get("scout", {}), postings_dir=Path(self.tmp.name))
        self.assertEqual(self.conn.execute("SELECT in_tracker FROM organizations WHERE name='Org A'").fetchone()[0], 1)


class I2FindRecruiterDoesNotHoldOrg(TodayBase):
    def test_added_recruiter_picked_next_day(self):
        people.dismiss(self.conn, self.ids["Rita"])
        people.dismiss(self.conn, self.ids["Rob"])
        r6 = self.today()[5]
        self.assertEqual(r6["kind"], "find_recruiter")
        org = self.conn.execute("SELECT name FROM organizations WHERE id=?", (r6["org_id"],)).fetchone()[0]
        rid = people.add_recruiter(self.conn, "New Recruiter", org, "https://www.linkedin.com/in/new", CFG)
        # The open find-recruiter task must not hold its org (one-org-per-day is checked separately).
        got = people.next_recruiter(self.conn, CFG, DAY1 + timedelta(days=1), set())
        self.assertEqual(got["id"], rid)


class I3SkipAndSentOnlyOnOpenPicks(TodayBase):
    def test_double_skip_makes_one_replacement(self):
        rows = self.today()
        people.skip(self.conn, rows[0]["id"], CFG, today=DAY1, draft_kw=self.kw)
        people.skip(self.conn, rows[0]["id"], CFG, today=DAY1, draft_kw=self.kw)
        n = self.conn.execute("SELECT count(*) FROM daily_picks WHERE slot=1 AND status='open'").fetchone()[0]
        self.assertEqual(n, 1)

    def test_skip_sent_pick_keeps_sent(self):
        rows = self.today()
        people.mark_sent(self.conn, rows[0]["id"], today=DAY1)
        people.skip(self.conn, rows[0]["id"], CFG, today=DAY1, draft_kw=self.kw)
        self.assertEqual(self.conn.execute("SELECT status FROM daily_picks WHERE id=?", (rows[0]["id"],)).fetchone()[0],
                         "sent")

    def test_double_sent_logs_once(self):
        rows = self.today()
        people.mark_sent(self.conn, rows[0]["id"], today=DAY1)
        people.mark_sent(self.conn, rows[0]["id"], today=DAY1)
        n = self.conn.execute("SELECT count(*) FROM events WHERE type='sent' AND person_id=?",
                              (rows[0]["person_id"],)).fetchone()[0]
        self.assertEqual(n, 1)


class I6EarlierOpenPicksShown(TodayBase):
    def test_earlier_open_picks_listed(self):
        self.today()
        earlier = people.open_earlier(self.conn, DAY1 + timedelta(days=2))
        self.assertEqual(len(earlier), 6)
        self.assertEqual(people.open_earlier(self.conn, DAY1 + timedelta(days=8)), [])   # expired by then

    def test_today_page_shows_earlier_picks_with_buttons(self):
        from fastapi.testclient import TestClient
        from jobsearch.web.app import create_app
        self.today()
        self.conn.commit()
        c = TestClient(create_app(self.db_path, draft_kw=self.kw, people_cfg=CFG, today=lambda: DAY1 + timedelta(days=1),
                                         allowed_hosts=("testserver",)))
        r = c.get("/today")
        self.assertIn("Still open from earlier days", r.text)
        first = self.conn.execute("SELECT id FROM daily_picks WHERE slot=1").fetchone()[0]
        self.assertIn(f"/today/{first}/not-now", r.text)
        self.assertNotIn(f"/today/{first}/sent", r.text)


class DraftErrorLeavesNoHalfPick(TodayBase):
    def test_draft_exception_removes_pick(self):
        with mock.patch.object(outreach, "draft", side_effect=outreach.OutreachError("bad profile")):
            with self.assertRaises(outreach.OutreachError):
                self.today()
        self.assertEqual(self.conn.execute("SELECT count(*) FROM daily_picks").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()


# ---------------------------------------------------------------- requested changes 2026-12-24 (night)

class RequestedChanges(TodayBase):
    def paper(self, title, org="Org A", year=2025):
        return {"signal": "paper", "quote": title, "url": "https://doi.org/x", "source": "openalex", "org": org,
                "year": year}

    def why_for(self, ev):
        self.conn.execute("UPDATE people SET evidence_json=? WHERE id=?", (json.dumps(ev), self.ids["Ada A1"]))
        self.conn.commit()
        row = [r for r in self.today() if r["person_id"] == self.ids["Ada A1"]][0]
        return Path(row["draft_path"]).read_text()

    def test_most_relevant_paper_wins(self):
        text = self.why_for([self.paper("Soil chemistry of wetlands", year=2026),
                             self.paper("Computer vision for human rights documentation", year=2024)])
        self.assertIn('"Computer vision for human rights documentation"', text)

    def test_tie_goes_to_newest(self):
        text = self.why_for([self.paper("Wetland soils", year=2023), self.paper("River sediments", year=2026)])
        self.assertIn('"River sediments"', text)

    def test_paper_from_another_org_not_used(self):
        text = self.why_for([self.paper("Human rights computer vision", org="Some Other University")])
        self.assertNotIn("Human rights computer vision", text)
        self.assertNotIn("[WHY THEM", text)            # role line or no sentence, never a placeholder

    def test_research_assistant_is_staff(self):
        self.assertEqual(people.role_tier("Research Assistant, Technology & Rights"), (0.6, "staff"))


class CleanTitles(unittest.TestCase):
    def test_markup_removed(self):
        from jobsearch.agents.people_openalex import clean_title
        self.assertEqual(clean_title("Detecting <i>damaged</i> CO<sub>2</sub> sites &amp; more  "),
                         "Detecting damaged CO2 sites & more")


class AffiliationCheck(PoolBase):
    def test_moved_author_becomes_lead(self):
        from tests.test_people_sources import FIX
        import httpx
        from jobsearch.agents import scout_fetch
        author = json.loads((FIX / "openalex_author.json").read_text())
        author["last_known_institutions"] = [{"display_name": "Example College", "country_code": "US"}]

        def handler(req):
            if req.url.path == "/robots.txt":
                return httpx.Response(404)
            if req.url.path == "/works":
                return httpx.Response(200, text=(FIX / "openalex_works.json").read_text())
            if req.url.path.startswith("/authors/"):
                return httpx.Response(200, json=author)
            return httpx.Response(404)
        f = scout_fetch.Fetcher(client=httpx.Client(transport=httpx.MockTransport(handler)), sleep=lambda s: None)
        people.discover(self.conn, f, DISC_CFG, sources={"openalex"}, scout_profile=SCOUT_PROFILE,
                        scout_cfg=SCOUT_CFG, today=date(2026, 12, 24))
        lee = self.conn.execute("SELECT pool, evidence_json FROM people WHERE name='Lee Senior'").fetchone()
        self.assertEqual(lee["pool"], "lead")          # paper org "Example Institute of XX", now at Example College
        self.assertIn("affiliation", [e["signal"] for e in json.loads(lee["evidence_json"])])

    def test_lead_org_match_is_whole_word(self):
        self.assertFalse(people.org_matches("MIT", "Smithsonian Institution"))
        self.assertTrue(people.org_matches("Example University", "Example University, Boston"))
        self.assertTrue(people.org_matches("example university", "Example University"))


# ---------------------------------------------------------------- second (short) review fixes

def _fetcher(author_search=None, author=None):
    import httpx
    from jobsearch.agents import scout_fetch
    from tests.test_people_sources import FIX

    def handler(req):
        path = req.url.path
        if path == "/robots.txt":
            return httpx.Response(404)
        if path == "/works":
            return httpx.Response(200, text=(FIX / "openalex_works.json").read_text())
        if path == "/authors" and author_search is not None:
            return httpx.Response(200, json=author_search)
        if path.startswith("/authors/") and author is not None:
            return httpx.Response(200, json=author)
        if path == "/people":
            return httpx.Response(200, text=(FIX / "team_page.html").read_text())
        return httpx.Response(404)
    return scout_fetch.Fetcher(client=httpx.Client(transport=httpx.MockTransport(handler)), sleep=lambda s: None)


MOVED_AUTHOR = {"id": "https://openalex.org/A2", "display_name": "Lee Senior",
                "affiliations": [{"institution": {"display_name": "Example Institute of XX", "country_code": "XX"}}],
                "last_known_institutions": [{"display_name": "Example College", "country_code": "US"}]}


class SecondReview(PoolBase):
    def disc(self, f, sources, cfg=DISC_CFG):
        return people.discover(self.conn, f, cfg, sources=sources, scout_profile=SCOUT_PROFILE, scout_cfg=SCOUT_CFG,
                               today=date(2026, 12, 24))

    def test_moved_author_stays_lead_after_confirmation_pass(self):
        f = _fetcher(author_search={"results": [MOVED_AUTHOR]}, author=MOVED_AUTHOR)
        self.disc(f, {"openalex"})
        self.assertEqual(self.conn.execute("SELECT pool FROM people WHERE name='Lee Senior'").fetchone()[0], "lead")

    def test_seed_lead_not_confirmed_by_past_job(self):
        org = tracker.get_or_create_org(self.conn, "Example Institute of XX", in_tracker=0)
        pid = tracker.upsert_person(self.conn, "Lee Senior", org, pool="lead", in_tracker=0, found_via="seed")
        self.conn.commit()
        people._confirm_leads(self.conn, _fetcher(author_search={"results": [MOVED_AUTHOR]}), DISC_CFG, {}, True)
        self.assertEqual(self.conn.execute("SELECT pool FROM people WHERE id=?", (pid,)).fetchone()[0], "lead")

    def test_ready_pool_person_demoted_when_moved(self):
        people.add_candidate(self.conn, Candidate("Lee Senior", "Example Institute of XX", found_via="team_page"),
                             DISC_CFG, scout_profile=SCOUT_PROFILE, scout_cfg=SCOUT_CFG)
        self.disc(_fetcher(author=MOVED_AUTHOR), {"openalex"})
        self.assertEqual(self.conn.execute("SELECT pool FROM people WHERE name='Lee Senior'").fetchone()[0], "lead")

    def test_moved_contact_untouched(self):
        org = tracker.get_or_create_org(self.conn, "Example Institute of XX")
        pid = tracker.upsert_person(self.conn, "Lee Senior", org)
        self.conn.commit()
        self.disc(_fetcher(author=MOVED_AUTHOR), {"openalex"})
        row = self.conn.execute("SELECT pool, in_tracker FROM people WHERE id=?", (pid,)).fetchone()
        self.assertEqual((row["pool"], row["in_tracker"]), (None, 1))

    def test_seed_text_never_fills_contact_fields(self):
        org = tracker.get_or_create_org(self.conn, "Mnemonic")
        pid = tracker.upsert_person(self.conn, "Hadi Example", org)
        self.conn.commit()
        people.add_candidate(self.conn, Candidate("Hadi Example", "Mnemonic", role="Managing Director", found_via="seed"),
                             DISC_CFG, pool="lead", scout_profile=SCOUT_PROFILE, scout_cfg=SCOUT_CFG)
        self.assertIsNone(self.conn.execute("SELECT role FROM people WHERE id=?", (pid,)).fetchone()[0])

    def test_honorifics_and_nicknames_match(self):
        self.assertTrue(people.same_person("Dr. Noa Example", "Noa Example"))
        self.assertTrue(people.same_person("Ana (Annie) Example", "Ana Example"))
        self.assertTrue(people.same_person("Ana (Annie) Example", "Annie Example"))

    def test_seed_lead_with_honorific_confirmed_by_page(self):
        org = tracker.get_or_create_org(self.conn, "Example Vision Lab", in_tracker=0)
        pid = tracker.upsert_person(self.conn, "Dr. Ada Lopez", org, pool="lead", in_tracker=0, found_via="seed")
        self.conn.commit()
        html = (Path(__file__).parent / "fixtures" / "people" / "team_page.html").read_text()
        people._confirm_leads(self.conn, None, DISC_CFG, {TEAM_URL: ("Example Vision Lab", html)}, False)
        self.assertEqual(self.conn.execute("SELECT pool FROM people WHERE id=?", (pid,)).fetchone()[0], "ready")


class TopicWordsFirst(TodayBase):
    def test_generic_word_does_not_beat_topic(self):
        from jobsearch.config import settings
        ev = [{"signal": "paper", "quote": "A research lab study of wetlands", "url": "u", "source": "openalex",
               "org": "Org A", "year": 2026},
              {"signal": "paper", "quote": "Documenting human rights abuses", "url": "u", "source": "openalex",
               "org": "Org A", "year": 2020}]
        with mock.patch.dict(settings["scout"], {"tracks": {"x": ["research", "lab", "study"]}}):
            self.conn.execute("UPDATE people SET evidence_json=? WHERE id=?", (json.dumps(ev), self.ids["Ada A1"]))
            self.conn.commit()
            row = [r for r in self.today() if r["person_id"] == self.ids["Ada A1"]][0]
        self.assertIn('"Documenting human rights abuses"', Path(row["draft_path"]).read_text())


# ---------------------------------------------------------------- location + excluded orgs (2026-12-24)

TIER_PROFILE = {"track_order": SCOUT_PROFILE["track_order"],
                "location_tiers": {"summer": [["berlin", "london"], ["western_europe"], ["north_america"]],
                                   "long": [["north_america"], ["berlin", "london"], ["europe", "western_europe"]]}}
GEO = {"geo": {"western_europe": ["germany", "united kingdom", "france"], "europe": ["poland"],
               "united_states": ["united states"], "canada": ["canada"]},
       "tracks": SCOUT_CFG["tracks"]}
LOC_CFG = {**DISC_CFG, "exclude_orgs": ["Federal Bureau of Investigation", "FBI"]}


class LocationAndExclusions(PoolBase):
    def add(self, name, org, code="", role="Professor"):
        pid, _ = people.add_candidate(self.conn, Candidate(name, org, role=role, found_via="openalex", org_country=code),
                                      LOC_CFG, scout_profile=TIER_PROFILE, scout_cfg=GEO)
        return pid

    def parts(self, pid):
        return json.loads(self.conn.execute("SELECT pick_parts FROM people WHERE id=?", (pid,)).fetchone()[0])

    def test_org_country_saved_from_openalex(self):
        self.add("Kay Berlin", "Technische Universität Berlin", "DE")
        self.assertEqual(self.conn.execute("SELECT country FROM organizations WHERE name='Technische Universität Berlin'")
                         .fetchone()[0], "Germany")

    def test_city_in_org_name_gets_top_tier(self):
        berlin = self.parts(self.add("Kay Berlin", "Technische Universität Berlin", "DE"))
        paris = self.parts(self.add("Pat Paris", "Sorbonne Example", "FR"))
        self.assertEqual(berlin["fit_parts"]["location_tier"], 1)
        self.assertEqual(paris["fit_parts"]["location_tier"], 2)
        self.assertGreater(berlin["fit"], paris["fit"])

    def test_outside_your_locations_excluded(self):
        pid = self.add("Ira Example", "Example University of Baghdad", "IQ")
        self.assertIn("outside your locations", self.parts(pid)["excluded"])
        self.assertIsNone(people.next_person(self.conn, LOC_CFG, DAY1, set()))

    def test_unknown_country_not_excluded(self):
        pid = self.add("Una Known", "Some Lab")
        self.assertNotIn("excluded", self.parts(pid))

    def test_excluded_org(self):
        pid = self.add("Eve Agent", "Federal Bureau of Investigation", "US")
        self.assertIn("citizenship", self.parts(pid)["excluded"])
        self.assertIsNone(people.next_person(self.conn, LOC_CFG, DAY1, set()))

    def test_openalex_candidate_has_org_country(self):
        from jobsearch.agents import people_openalex as oa
        cands = oa.search_topic(make_fetcher(), "x", today=date(2026, 12, 24))
        self.assertEqual({c.name: c.org_country for c in cands}["Lee Senior"], "XX")


class CountryCodeCollision(LocationAndExclusions):
    def test_india_code_is_not_indiana(self):
        from jobsearch.config import settings
        real_geo = {"geo": settings["scout"]["geo"], "tracks": SCOUT_CFG["tracks"]}
        pid, _ = people.add_candidate(self.conn, Candidate("Ina Example", "Example Institute of Technology",
                                                           role="Professor", found_via="openalex", org_country="IN"),
                                      LOC_CFG, scout_profile=TIER_PROFILE, scout_cfg=real_geo)
        self.assertIn("outside your locations", self.parts(pid)["excluded"])


# ---------------------------------------------------------------- org country backfill (2026-12-24)

def inst_fetcher(results, seen=None):
    """OpenAlex /institutions answers `results`; anything else 404."""
    import httpx
    from jobsearch.agents import scout_fetch

    def handler(req):
        if seen is not None:
            seen.append(req)
        if req.url.path == "/institutions":
            return httpx.Response(200, json={"results": results})
        return httpx.Response(404)
    return scout_fetch.Fetcher(client=httpx.Client(transport=httpx.MockTransport(handler)), sleep=lambda s: None)


KAIST = {"id": "https://openalex.org/I9", "display_name": "Korea Advanced Institute of Science and Technology",
         "display_name_acronyms": ["KAIST"], "display_name_alternatives": [], "country_code": "KR"}


class OrgCountryBackfill(LocationAndExclusions):
    def test_lookup_matches_acronym(self):
        from jobsearch.agents import people_openalex as oa
        self.assertEqual(oa.institution_country(inst_fetcher([KAIST]), "KAIST"), "KR")

    def test_lookup_rejects_other_name(self):
        from jobsearch.agents import people_openalex as oa
        self.assertEqual(oa.institution_country(inst_fetcher([KAIST]), "Kyoto Lab"), "")

    def test_backfill_saves_country_and_excludes(self):
        pid = self.add("Kim Example", "KAIST")
        self.assertNotIn("excluded", self.parts(pid))
        rep = people.backfill_countries(self.conn, inst_fetcher([KAIST]), LOC_CFG,
                                        scout_profile=TIER_PROFILE, scout_cfg=GEO)
        self.assertEqual(rep["filled"], 1)
        self.assertEqual(self.conn.execute("SELECT country FROM organizations WHERE name='KAIST'").fetchone()[0],
                         "Other country (KR)")
        self.assertIn("outside your locations", self.parts(pid)["excluded"])

    def test_backfill_skips_your_own_orgs_and_known_countries(self):
        own = tracker.get_or_create_org(self.conn, "KAIST")          # in your tracker: never touched
        self.conn.execute("UPDATE organizations SET in_tracker = 1 WHERE id = ?", (own,))
        self.add("Kim Example", "KAIST")
        self.add("Kay Berlin", "Technische Universität Berlin", "DE")
        seen = []
        rep = people.backfill_countries(self.conn, inst_fetcher([KAIST], seen), LOC_CFG,
                                        scout_profile=TIER_PROFILE, scout_cfg=GEO)
        self.assertEqual((rep["filled"], len(seen)), (0, 0))

    def test_no_match_counts_as_unknown(self):
        self.add("Kim Example", "Kyoto Lab")
        rep = people.backfill_countries(self.conn, inst_fetcher([KAIST]), LOC_CFG,
                                        scout_profile=TIER_PROFILE, scout_cfg=GEO)
        self.assertEqual((rep["filled"], rep["unknown"]), (0, ["Kyoto Lab"]))


# ---------------------------------------------------------------- marking a pool person you contacted yourself

from tests.test_people_pool import PeopleCli  # noqa: E402


class MarkClaimsPoolPerson(PeopleCli):
    def test_mark_sent_moves_lead_into_tracker(self):
        self.run_cli("init")
        conn = db.connect(self.db)
        org = tracker.get_or_create_org(conn, "Hidden Lab", in_tracker=0)
        pid = tracker.upsert_person(conn, "Lea Lead", org, pool="lead", in_tracker=0)
        conn.commit(); conn.close()
        self.run_cli("mark", str(pid), "sent", "--date", "2026-12-01")
        conn = db.connect(self.db)
        row = conn.execute("SELECT pool, in_tracker, status FROM people WHERE id=?", (pid,)).fetchone()
        self.assertEqual((row["pool"], row["in_tracker"], row["status"]), (None, 1, "sent"))
        self.assertIn("Lea Lead", [r["name"] for r in tracker.list_people(conn)])
        conn.close()
