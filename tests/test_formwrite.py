"""Answers for form boxes nobody prepared: her approved text, picked by the (faked) local model."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from jobsearch.agents import formwrite as fw, outreach

FACTS = """facts:
- {id: mesh-story, text: "I built a mesh tool. It repairs holes in scans.", source: x, allowed_uses: [cv], status: approved}
- {id: atlas-story, text: "With two students, I am planning an atlas.", source: x, allowed_uses: [cv], status: approved}
- {id: secret-story, text: "I won a prize.", source: x, allowed_uses: [cv], status: pending}
- {id: teach-1, text: "Taught 12 students to use Blender.", source: x, allowed_uses: [cv], status: approved}
"""
POSTING = "You run automated protocols on Hamilton robots in our lab."


class Write(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "facts.yaml"
        self.path.write_text(FACTS, encoding="utf-8")
        self.seen = []
        profile = mock.patch.object(outreach, "load_profile", return_value=mock.Mock(never_say=[]))     # not the owner's real one
        profile.start()
        self.addCleanup(profile.stop)

    def write(self, question, picks="0", say="", hint="", **kw):
        def ask(messages):
            self.seen.append(messages[-1]["content"])
            return picks if messages[-1]["content"].startswith("Facts:") else say
        return fw.write(question, hint, org="Org A", posting=POSTING, ask=ask, facts_path=self.path, **kw)

    def test_the_answer_is_approved_text_word_for_word(self):
        self.assertEqual(self.write("Which tools have you built?", "1"), ("I built a mesh tool. It repairs holes in scans.", True))
        self.assertNotIn("atlas", self.seen[0])                 # still planned
        self.assertNotIn("prize", self.seen[0])                 # not approved
        self.assertEqual(self.write("Which students have you taught to use Blender?", "2"), ("I taught 12 students to use Blender.", True))
        self.assertEqual(self.write("Which tools have you built?", "I founded a company"), ("", False))
        self.assertEqual(self.write("Which tools have you built?", "0"), ("", False))
        self.assertEqual(self.write("Which tools have you built?", "99"), ("", False))

    def test_limits_keep_whole_sentences(self):
        self.assertEqual(self.write("Which tools have you built?", "1", room=25)[0], "I built a mesh tool.")
        self.assertEqual(self.write("Which tools have you built? Max 6 words", "1")[0], "I built a mesh tool.")

    def test_an_interest_sentence_only_from_the_posting(self):
        good = "I would like to run automated protocols on Hamilton robots."
        self.assertEqual(self.write("What excites you about lab work?", say=good), (good, False))
        self.assertEqual(self.write("What excites you about lab work?", "1", good), (f"I built a mesh tool. It repairs holes in scans. {good}", False))
        for bad in ("I have always loved Hamilton robots in the lab.", "I would like to use my years of experience on robots.",
                    "I would like to run protocols on Tecan robots here.", "I would like to run 40 protocols on Hamilton robots."):
            self.assertEqual(self.write("What excites you about lab work?", say=bad), ("", False), bad)
        self.assertEqual(self.write("Which tools have you built?", "1", good, "We're interested in hearing about it."), ("I built a mesh tool. It repairs holes in scans.", True))
        self.seen.clear()
        self.write("What excites you about lab work?", say=good, hint="Please don't use AI to answer this.")
        self.assertTrue(all(x.startswith("Facts:") for x in self.seen))        # no sentence of the model there

    def test_yes_only_when_a_fact_of_finished_work_names_it(self):
        says = lambda label: fw.experience(label, self.path)
        self.assertEqual(says("Do you have experience with Blender?"), "Yes")
        self.assertEqual(says("Do you have experience writing tests or working with Maya and Blender"), "Yes")
        for label in ("Do you have experience with Maya?", "Do you have experience with Blender and Maya?", "Do you have 3 years of experience with Blender?",
                      "Do you have professional experience with Blender?", "Are you willing to undergo a background check?", "Do you like Blender?"):
            self.assertEqual(says(label), "", label)

    def test_which_boxes(self):
        long = lambda label, kind="long", **kw: fw.writable({"label": label, "kind": kind, **kw})
        for label in ("Which tools have you built?", "What excites you about protein engineering?", "Describe your experience with robots"):
            self.assertTrue(long(label), label)
        self.assertTrue(long("Describe your experience with robots", "text"))
        for label in ("Describe a time you had a conflict with a teammate", "What are your salary expectations?", "Do you need a visa? Explain",
                      "How many years of experience do you have with Python?", "Please list two references", "Did you use AI to write your application?",
                      "Do you have a disability you want to share?", "Can you relocate to our office? Explain"):
            self.assertFalse(long(label), label)
        self.assertFalse(long("Favourite editor or IDE", "text"))
        self.assertFalse(long("Describe your experience with robots", "choice"))


if __name__ == "__main__":
    unittest.main()
