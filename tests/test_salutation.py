"""Greeting (owner decision, 2026-12-28): "Hello <first name>," by default; someone much more senior gets their full name
(Mr./Ms. is never guessed from a name); Professor / Dr. titles from their role stay. Cover letters keep "Dear"."""
import unittest
from pathlib import Path

from jobsearch.agents import outreach
from jobsearch.agents.outreach import Recipient, default_salutation

ROOT = Path(__file__).resolve().parents[1]


def r(name, role=""):
    return Recipient(person_id=1, org_id=1, name=name, org="Lumen Optics", role=role)


class Salutation(unittest.TestCase):
    def test_peer_gets_first_name(self):
        self.assertEqual(default_salutation(r("Alex Example", "Camera Software")), "Alex")
        self.assertEqual(default_salutation(r("Sam Rivera", "Engineer")), "Sam")
        self.assertEqual(default_salutation(r("Sam Rivera", "Recruiter")), "Sam")
        self.assertEqual(default_salutation(r("Sam Rivera", "Engineering Manager")), "Sam")

    def test_senior_gets_full_name(self):
        for role in ("VP of Software", "Co-Founder and CEO", "CTO", "Director of Optics", "Head of Research",
                     "Chief Scientist", "President", "Vice President, Engineering", "Partner"):
            self.assertEqual(default_salutation(r("Jordan Senior", role)), "Jordan Senior", role)

    def test_titles_from_role_stay(self):
        self.assertEqual(default_salutation(r("Ada Lopez", "Professor of CS")), "Professor Lopez")
        self.assertEqual(default_salutation(r("Dr. Ada Lopez", "Researcher")), "Dr. Lopez")

    def test_never_mr_or_ms(self):
        for role in ("", "CEO", "Engineer"):
            s = default_salutation(r("Sam Rivera", role))
            self.assertNotRegex(s, r"\b(Mr|Ms|Mrs)\b")

    def test_org_only(self):
        self.assertEqual(default_salutation(r("", "")), "Lumen Optics Team")

    def test_message_templates_say_hello_not_dear(self):
        for f in (ROOT / "prompts" / "outreach").glob("*.txt"):
            text = f.read_text(encoding="utf-8")
            if "$salutation" in text:
                self.assertIn("Hello $salutation,", text, f.name)
                self.assertNotIn("Dear", text, f.name)
