"""Optional LLM pass: which rows are scored, caching, bad JSON, server down, prompt privacy. No network."""
import json
import tempfile
import unittest
from pathlib import Path

import httpx

from jobsearch import db, llm
from jobsearch.config import ROOT, settings
from jobsearch.agents import scout
from jobsearch.agents.scout_fetch import Posting
try:
    from tests.test_scout import PROFILE
except ImportError:          # run by `unittest discover -s tests`
    from test_scout import PROFILE

CFG = settings["scout"]


class FakeChat:
    def __init__(self, replies=None, error=None):
        self.replies, self.error, self.calls = list(replies or []), error, []

    def __call__(self, messages, **kw):
        self.calls.append(messages)
        if self.error:
            raise self.error
        if self.replies:
            return self.replies.pop(0)
        return json.dumps({"track": "cv_robotics_research", "score": 7.5, "why": "Robotics research lab."})


class LLMPassTests(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        db.migrate(self.conn)
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        texts = ["Robotics research lab, papers, perception.", "Vision research lab.", "Research on NGOs.",
                 "Widgets.", "Office support. PhD students only."]
        for i, t in enumerate(texts):
            scout.save_posting(self.conn, Posting(org=f"Org {i}", title=f"Summer Research Intern {i}",
                                                  location="Berlin", text=t + " Summer 2027.",
                                                  url=f"https://ex.org/{i}"), postings_dir=d, cfg=CFG)

    def tearDown(self):
        self.tmp.cleanup()

    def run_pass(self, chat, top_n=2):
        return scout.llm_pass(self.conn, "summer", PROFILE, CFG, top_n=top_n, chat_fn=chat)

    def test_llm_pass_scores_top_n_and_checks(self):
        chat = FakeChat()
        r = self.run_pass(chat)
        self.assertEqual(len(chat.calls), 3)             # top 2 + the 'PhD students only' check row
        self.assertEqual(r["scored"], 3)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM llm_scores").fetchone()[0], 3)

    def test_llm_cached(self):
        self.run_pass(FakeChat())
        chat = FakeChat()
        r = self.run_pass(chat)
        self.assertEqual((r["cached"], len(chat.calls)), (3, 0))

    def test_llm_invalid_json_retry(self):
        r = self.run_pass(FakeChat(replies=["sure!", json.dumps({"track": "other", "score": 3, "why": "x"})]), top_n=1)
        self.assertEqual(r["scored"], 2)
        bad = FakeChat(replies=["no", "still no"])
        self.conn.execute("DELETE FROM llm_scores")
        r = self.run_pass(bad, top_n=1)
        self.assertEqual(r["failed"], 1)
        self.assertEqual(r["scored"], 1)

    def test_llm_score_clamped(self):
        self.run_pass(FakeChat(replies=[json.dumps({"track": "other", "score": 14, "why": "x"})] * 3))
        self.assertLessEqual(self.conn.execute("SELECT max(score) FROM llm_scores").fetchone()[0], 10)

    def test_llm_unavailable(self):
        before = [tuple(r) for r in self.conn.execute("SELECT id, rule_score FROM opportunities")]
        r = self.run_pass(FakeChat(error=llm.LLMUnavailable("down")))
        self.assertTrue(r["unavailable"])
        self.assertEqual(self.conn.execute("SELECT count(*) FROM llm_scores").fetchone()[0], 0)

    def test_prompt_has_no_personal_text(self):
        for f in (ROOT / "prompts" / "scout").glob("*.txt"):
            t = f.read_text()
            self.assertIn("{priorities}", t)
            # Generic check: no place names and no visa words; goals come only through {priorities}.
            places = [w for k, ws in CFG["geo"].items() if not k.endswith("_codes") for w in ws if len(w) > 3]
            for bad in places + ["visa", "sponsor", "citizen"]:
                self.assertNotIn(bad, t.lower(), f"{bad} in {f.name}")
        self.assertEqual(len(list((ROOT / "prompts" / "scout").glob("score_*.txt"))), 2)


class ChatTests(unittest.TestCase):
    def test_chat_posts_openai_shape(self):
        seen = {}

        def handler(req):
            seen["path"] = req.url.path
            seen["body"] = json.loads(req.content)
            return httpx.Response(200, json={"choices": [{"message": {"content": "hello"}}]})

        out = llm.chat([{"role": "user", "content": "hi"}], model="m",
                       client=httpx.Client(transport=httpx.MockTransport(handler)))
        self.assertEqual(out, "hello")
        self.assertTrue(seen["path"].endswith("/chat/completions"))
        self.assertEqual(seen["body"]["model"], "m")
        self.assertEqual(seen["body"]["messages"][0]["content"], "hi")

    def test_chat_unavailable(self):
        def handler(req):
            raise httpx.ConnectError("refused")
        with self.assertRaises(llm.LLMUnavailable):
            llm.chat([{"role": "user", "content": "hi"}], client=httpx.Client(transport=httpx.MockTransport(handler)))


if __name__ == "__main__":
    unittest.main()
