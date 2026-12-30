"""Fact bank tests. Made-up facts only, written to a temp file (never data/facts.yaml)."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from jobsearch import facts


def write(path, text):
    Path(path).write_text(text, encoding="utf-8")


GOOD = """
facts:
  - id: lab-ra
    text: Research assistant at Example Lab.
    source: "role: Example Lab RA"
    allowed_uses: [cv, outreach]
    status: approved
  - id: side-project
    text: "TODO: write this"
    source: "project: Side project"
    allowed_uses: [cv]
    status: pending
  - id: talk
    text: Gave a talk at Example Workshop.
    source: "project: talk"
    allowed_uses: [outreach]
    status: approved
"""


class FactBankTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "facts.yaml"

    def tearDown(self):
        self.tmp.cleanup()

    def test_unchanged_file_is_parsed_once_and_changes_are_seen(self):
        write(self.path, GOOD)
        with mock.patch.object(facts.yaml, "safe_load", wraps=facts.yaml.safe_load) as parse:
            first = facts.load(self.path)
            first.facts[0].text = "changed in memory only"
            first.facts[0].allowed_uses.append("cv")
            again = facts.load(self.path)
            self.assertLessEqual(parse.call_count, 1)
        self.assertEqual(again.facts[0].text, "Research assistant at Example Lab.")
        self.assertEqual(again.facts[0].allowed_uses, ["cv", "outreach"])
        write(self.path, GOOD.replace("Example Lab.", "Another Lab."))
        self.assertIn("Another Lab", facts.load(self.path).facts[0].text)

    def load_bad(self, text):
        write(self.path, text)
        with self.assertRaises(facts.FactBankError) as cm:
            facts.load(self.path)
        return str(cm.exception)

    # --- validation ---
    def test_valid_file_loads(self):
        write(self.path, GOOD)
        self.assertEqual([f.id for f in facts.load(self.path).facts], ["lab-ra", "side-project", "talk"])

    def test_missing_file_is_empty_bank(self):
        self.assertEqual(facts.load(self.path).facts, [])

    def test_duplicate_ids_rejected(self):
        msg = self.load_bad(GOOD + """
  - id: lab-ra
    text: Something else.
    source: "role: x"
    allowed_uses: [cv]
""")
        self.assertIn("duplicate fact ids: lab-ra", msg)

    def test_empty_text_rejected(self):
        msg = self.load_bad("facts:\n  - {id: a, text: '   ', source: s, allowed_uses: [cv]}\n")
        self.assertIn("facts.0.text: must not be empty", msg)

    def test_unknown_field_rejected(self):
        msg = self.load_bad("facts:\n  - {id: a, text: t, source: s, allowed_uses: [cv], numbr: 5}\n")
        self.assertIn("numbr", msg)

    def test_unknown_top_level_key_rejected(self):
        self.assertIn("fact: Extra inputs are not permitted", self.load_bad("facts: []\nfact: []\n"))

    def test_bad_status_and_use_rejected(self):
        self.assertIn("status", self.load_bad("facts:\n  - {id: a, text: t, source: s, allowed_uses: [cv], status: done}\n"))
        self.assertIn("allowed_uses", self.load_bad("facts:\n  - {id: a, text: t, source: s, allowed_uses: [blog]}\n"))
        self.assertIn("allowed_uses", self.load_bad("facts:\n  - {id: a, text: t, source: s, allowed_uses: []}\n"))

    def test_bad_id_rejected(self):
        self.assertIn("lowercase", self.load_bad("facts:\n  - {id: 'Lab RA', text: t, source: s, allowed_uses: [cv]}\n"))

    def test_approved_todo_rejected(self):
        msg = self.load_bad("facts:\n  - {id: a, text: 'TODO x', source: s, allowed_uses: [cv], status: approved}\n")
        self.assertIn("still contains TODO", msg)

    # --- what agents see ---
    def test_only_approved_facts_reach_agents(self):
        write(self.path, GOOD)
        self.assertEqual([f.id for f in facts.approved_facts(path=self.path)], ["lab-ra", "talk"])
        self.assertEqual([f.id for f in facts.approved_facts("cv", path=self.path)], ["lab-ra"])
        self.assertEqual([f.id for f in facts.approved_facts("outreach", path=self.path)], ["lab-ra", "talk"])

    # --- add / approve / check ---
    def test_add_is_pending_and_rejects_duplicates(self):
        f = facts.add("new-fact", "Did a thing.", "project: thing", ["cv"], path=self.path)
        self.assertEqual(f.status, "pending")
        self.assertEqual(facts.approved_facts(path=self.path), [])
        with self.assertRaises(facts.FactBankError):
            facts.add("new-fact", "Again.", "project: thing", ["cv"], path=self.path)

    def test_approve_refuses_todo_and_unknown_id(self):
        write(self.path, GOOD)
        with self.assertRaises(facts.FactBankError):
            facts.approve("side-project", path=self.path)
        with self.assertRaises(facts.FactBankError):
            facts.approve("nope", path=self.path)

    def test_approve_then_save_round_trip(self):
        facts.add("x", "Wrote X.", "project: X", ["cv", "outreach"], path=self.path)
        facts.approve("x", path=self.path)
        reloaded = facts.load(self.path)
        self.assertEqual(reloaded.get("x").status, "approved")
        self.assertTrue(self.path.read_text().startswith("# Fact bank"))

    def test_check_lists_todos(self):
        write(self.path, GOOD)
        self.assertEqual(facts.check(self.path), ["side-project: text is still a TODO"])

    def test_text_copied_verbatim(self):
        text = "Built 3 tools; cut runtime 40% (see note)."
        facts.add("exact", text, "project: e", ["cv"], path=self.path)
        self.assertEqual(facts.load(self.path).get("exact").text, text)


if __name__ == "__main__":
    unittest.main()
