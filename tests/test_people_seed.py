"""Seed-chat leads (stage 5b): names from an old chat are unconfirmed leads, never picked until checked."""
import json
import unittest
from pathlib import Path

from jobsearch import llm
from jobsearch.agents import people, people_seed
from tests.test_people_pool import DISC_CFG, PoolBase
from tests.test_people_score import SCOUT_CFG, SCOUT_PROFILE
from tests.test_people_today import DAY1, TodayBase

TEXT = (Path(__file__).parent / "fixtures" / "people" / "seed_chat.txt").read_text(encoding="utf-8")


def unavailable(messages, **kw):
    raise llm.LLMUnavailable("no server")


class Extract(unittest.TestCase):
    def test_fallback_on_unavailable(self):
        leads = people_seed.extract_leads(TEXT, chat_fn=unavailable)
        got = [(c.name, c.org, c.role) for c in leads]
        self.assertEqual(got, [
            ("Alex (Al) Example", "The Example Fund", ""),
            ("Bo Sample", "ShadowCo", "OSINT trainer"),
            ("Cy Person", "Okta", "OSINT analyst"),
            ("Dr. Di Doctor", "FrauenCode", "founder"),
            ("Ed Alum", "Nardello", "Brown alum in OSINT and investigations"),
            ("Flo Coordinator", "Tactical Example", ""),
            ("Gus Director", "Mnemonic", "Managing Director"),
        ])
        self.assertTrue(all(c.found_via == "seed" for c in leads))
        self.assertIn("AI evals for social impact", leads[0].bio)       # the chat's reason is kept as text

    def test_llm_path(self):
        def fake(messages, **kw):
            return 'Here you go:\n[{"name": "Bo Sample", "org": "ShadowCo", "role": "OSINT trainer", "why": "x"},' \
                   ' {"name": "No Org", "org": "", "role": "", "why": ""}]'
        leads = people_seed.extract_leads(TEXT, chat_fn=fake)
        self.assertEqual([(c.name, c.org, c.role, c.bio) for c in leads], [("Bo Sample", "ShadowCo", "OSINT trainer", "x")])

    def test_bad_llm_json_falls_back(self):
        leads = people_seed.extract_leads(TEXT, chat_fn=lambda m, **kw: "not json at all")
        self.assertEqual(len(leads), 7)


class SeedInPool(TodayBase):
    def test_leads_not_ready_and_never_picked(self):
        path = Path(self.tmp.name) / "seed.txt"
        path.write_text(TEXT, encoding="utf-8")
        cfg = {**DISC_CFG, "seed": str(path)}
        r = people.discover(self.conn, None, cfg, sources={"seed"}, scout_profile=SCOUT_PROFILE, scout_cfg=SCOUT_CFG,
                            chat_fn=unavailable)
        self.assertEqual(r["added"], 7)
        self.assertEqual(r["leads_confirmed"], 0)          # new leads are not "confirmed" (was negative)
        pools = {x[0] for x in self.conn.execute("SELECT pool FROM people WHERE found_via='seed'")}
        self.assertEqual(pools, {"lead"})
        # Seed text is an old chat, not their own page: no warm-link evidence from it.
        ed = self.conn.execute("SELECT evidence_json FROM people WHERE name='Ed Alum'").fetchone()[0]
        self.assertEqual(json.loads(ed), [])
        picked = {x["person_id"] for x in people.make_today(self.conn, DISC_CFG, today=DAY1, draft_kw=self.kw)}
        seed_ids = {x[0] for x in self.conn.execute("SELECT id FROM people WHERE found_via='seed'")}
        self.assertFalse(picked & seed_ids)


if __name__ == "__main__":
    unittest.main()
