"""Outreach tests. Made-up facts, people and profile in temp files; the real templates in prompts/."""
import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

import yaml

from jobsearch import db, tracker
from jobsearch.agents import outreach

FACTS = {"facts": [
    {"id": "profile-name", "text": "Pat Example", "source": "t", "allowed_uses": ["cv", "outreach"], "status": "approved"},
    {"id": "outreach-intro", "text": "I am a third-year student at Example University studying Computer Science",
     "source": "t", "allowed_uses": ["outreach"], "status": "approved"},
    {"id": "outreach-laidlaw", "text": "As a Laidlaw Scholar, I have funding for a summer research project.",
     "source": "t", "allowed_uses": ["outreach"], "status": "approved"},
    {"id": "outreach-sig-school", "text": "Example University, Class of 2028", "source": "t",
     "allowed_uses": ["outreach"], "status": "approved"},
    {"id": "vision-lab-role", "text": "Example Vision Lab, Research Assistant | Exampletown, EX | Feb 2026 – Present",
     "source": "t", "allowed_uses": ["cv", "outreach"], "status": "approved"},
    {"id": "vision-lab-1", "text": "Conduct research on 3D mesh segmentation with neural networks.", "source": "t",
     "allowed_uses": ["cv", "outreach"], "status": "approved"},
    {"id": "archive-1", "text": "Built Python scrapers for UN human rights archives.", "source": "t",
     "allowed_uses": ["cv", "outreach"], "status": "approved"},
    {"id": "archive-2", "text": "Designing an NLP pipeline to link case documents.", "source": "t",
     "allowed_uses": ["cv", "outreach"], "status": "approved"},          # -ing: never a credibility line
    {"id": "secret-1", "text": "Led a project nobody approved.", "source": "t",
     "allowed_uses": ["cv", "outreach"], "status": "pending"},
    {"id": "cv-only-1", "text": "Managed a cv-only thing.", "source": "t", "allowed_uses": ["cv"], "status": "approved"},
]}
PROFILE = {"name": "profile-name", "intro": "outreach-intro", "laidlaw": "outreach-laidlaw",
           "signature": ["profile-name", "outreach-sig-school"], "availability": "Mondays after 2 p.m. ET",
           "exclude": ["outreach-*", "profile-*"]}
TODAY = date(2026, 12, 23)


class OutreachBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.facts = d / "facts.yaml"
        self.facts.write_text(yaml.safe_dump(FACTS, allow_unicode=True))
        self.profile = d / "outreach.yaml"
        self.profile.write_text(yaml.safe_dump(PROFILE, allow_unicode=True))
        self.out = d / "drafts"
        self.conn = db.connect(":memory:")
        db.migrate(self.conn)
        self.lab = tracker.get_or_create_org(self.conn, "Example Vision Lab", hires_international="yes")
        self.ngo = tracker.get_or_create_org(self.conn, "Example Rights Watch")
        self.prof = tracker.upsert_person(self.conn, "Ada Lopez", self.lab, role="Professor of Computer Science",
                                          email="ada@example.org", notes="3D mesh segmentation, geometry")
        self.alum = tracker.upsert_person(self.conn, "Sam Rivera", self.ngo, role="Researcher",
                                          relationship="alumni", email="sam@example.org")
        self.li = tracker.upsert_person(self.conn, "Kim Park", self.ngo, role="Investigator",
                                        profile_url="https://www.linkedin.com/in/example")
        self.conn.commit()

    def tearDown(self):
        self.tmp.cleanup()

    def run_draft(self, person_id=None, today=TODAY, **kw):
        return outreach.draft(self.conn, person_id, today=today, facts_path=self.facts,
                              profile_path=self.profile, out_dir=self.out, **kw)

    def text(self, res):
        return res.path.read_text(encoding="utf-8")


class Choosing(OutreachBase):
    def test_professor_gets_formal_inquiry(self):
        r = self.run_draft(self.prof, why="I read your paper on mesh segmentation")
        self.assertEqual((r.kind, r.channel), ("inquiry", "email"))
        t = self.text(r)
        self.assertIn("Hello Professor Lopez,", t)
        self.assertIn("Subject: Summer 2027 Internship Inquiry – Laidlaw Scholar at Brown University", t)
        self.assertIn("Best regards,\nPat Example\nExample University, Class of 2028", t)
        self.assertIn("My résumé is attached", t)

    def test_alum_gets_informational_warm(self):
        r = self.run_draft(self.alum, why="Your work on archives caught my eye")
        self.assertEqual(r.kind, "informational")
        t = self.text(r)
        self.assertIn("Subject: Career Inquiry from a Brown Student", t)
        self.assertIn("Hello Sam,", t)                         # first name; no Mr./Ms. guessed
        self.assertIn("Warm regards,", t)
        self.assertNotIn("hiring", t.lower())

    def test_no_email_but_linkedin_url_gives_linkedin_message(self):
        r = self.run_draft(self.li, why="I follow your investigations")
        self.assertEqual(r.channel, "linkedin")
        t = self.text(r)
        self.assertNotIn("Subject:", t)
        self.assertIn("never visits it", t)
        self.assertTrue(t.rstrip().endswith("Pat Example"))     # short signature

    def test_org_only_inquiry(self):
        r = self.run_draft(None, org_id=self.ngo, why="Your recent report on detention was important")
        self.assertIn("Hello Example Rights Watch Team,", self.text(r))

    def test_salutation_and_tone_are_stored(self):
        self.run_draft(self.alum, salutation="Dr. Rivera", tone="formal", why="x")
        row = self.conn.execute("SELECT salutation, tone FROM people WHERE id=?", (self.alum,)).fetchone()
        self.assertEqual((row["salutation"], row["tone"]), ("Dr. Rivera", "formal"))
        r = self.run_draft(self.alum, kind="informational", why="x")
        self.assertIn("Hello Dr. Rivera,", self.text(r))


class Facts(OutreachBase):
    def test_credibility_matches_recipient_and_is_framed_verbatim(self):
        tracker.add_opportunity(self.conn, self.lab, "Summer Intern")      # summer-list job: Laidlaw line is included
        self.conn.commit()
        r = self.run_draft(self.prof, why="Your lab's mesh segmentation work")
        t = self.text(r)
        self.assertIn("As a Research Assistant at Example Vision Lab, I conduct research on 3D mesh "
                      "segmentation with neural networks.", t)
        rec = json.loads(r.path.with_suffix(".facts.json").read_text())
        self.assertIn("vision-lab-1", rec["facts"])
        self.assertEqual(rec["facts"][:3], ["profile-name", "outreach-intro", "outreach-laidlaw"])

    def test_never_uses_pending_cv_only_or_ing_facts(self):
        r = self.run_draft(self.prof, why="Your lab links case documents with NLP; I managed projects")
        t = self.text(r)
        for bad in ("Led a project nobody", "led a project nobody", "Managed a cv-only", "managed a cv-only",
                    "esigning an NLP pipeline"):
            self.assertNotIn(bad, t)

    def test_fact_override_must_be_approved_outreach(self):
        with self.assertRaisesRegex(outreach.OutreachError, "secret-1"):
            self.run_draft(self.prof, fact_ids=["secret-1"], why="x")
        r = self.run_draft(self.prof, fact_ids=["archive-1"], why="x")
        self.assertIn("I built Python scrapers for UN human rights archives.", self.text(r))

    def test_profile_slot_not_allowed_for_outreach_fails_loudly(self):
        self.profile.write_text(yaml.safe_dump({**PROFILE, "intro": "cv-only-1"}))
        with self.assertRaisesRegex(outreach.OutreachError, "not allowed for outreach"):
            self.run_draft(self.prof, why="x")

    def test_sentence_ready(self):
        self.assertTrue(outreach.sentence_ready("Built a thing."))
        self.assertTrue(outreach.sentence_ready("Co-led a team."))
        self.assertFalse(outreach.sentence_ready("Developer on a joint investigation."))
        self.assertFalse(outreach.sentence_ready("Planning scrapers for UN databases."))
        self.assertFalse(outreach.sentence_ready("Organized by a university, an excavation."))


class Checks(OutreachBase):
    def test_missing_why_uses_role_line_not_a_placeholder(self):
        # Owner decision 2026-12-27: drafts are ready to send; with no notes the why-line comes from their role.
        r = self.run_draft(self.prof)
        self.assertFalse(any("WHY THEM" in p for p in r.problems))
        self.assertNotIn("[WHY THEM", self.text(r))

    def test_banned_and_flowery_words_flagged(self):
        r = self.run_draft(self.alum, why="I am passionate about this and wonder: are you hiring")
        joined = " ".join(r.problems)
        self.assertIn("are you hiring", joined)
        self.assertIn("passionate", joined)

    def test_word_limit(self):
        r = self.run_draft(self.alum, why="word " * 160)
        self.assertTrue(any("words; limit" in p for p in r.problems))

    def test_work_auth_warning_on_top(self):
        r = self.run_draft(self.alum, why="x")             # NGO's policy unknown
        self.assertTrue(self.text(r).splitlines()[1].startswith("CHECK FIRST: Work authorization"))

    def test_drafted_event_recorded(self):
        self.run_draft(self.prof, why="x")
        st = self.conn.execute("SELECT status FROM people WHERE id=?", (self.prof,)).fetchone()["status"]
        self.assertEqual(st, "drafted")


class Pacing(OutreachBase):
    def test_blocked_means_no_file(self):
        tracker.record_event(self.conn, "sent", person_id=self.alum, at="2026-12-20")
        r = self.run_draft(self.li, why="x")                # same org, 3 days later
        self.assertTrue(r.blocked)
        self.assertIsNone(r.path)
        self.assertFalse(self.out.exists() and any(self.out.iterdir()))

    def test_followup_only_when_due_then_same_thread_allowed(self):
        first = self.run_draft(self.prof, why="x")
        tracker.record_event(self.conn, "sent", person_id=self.prof, at="2026-12-01")
        r = self.run_draft(self.prof, today=date(2026, 12, 5))
        self.assertTrue(r.blocked)                           # follow-up not due until 12-11
        r = self.run_draft(self.prof)                        # 12-23: due, and org pacing skipped
        self.assertEqual(r.kind, "followup")
        t = self.text(r)
        subj = json.loads(first.path.with_suffix(".facts.json").read_text())["subject"]
        self.assertIn(f"Subject: Re: {subj}", t)
        self.assertIn("my message from 2026-12-01", t)

    def test_thank_you_after_call(self):
        tracker.record_event(self.conn, "sent", person_id=self.prof, at="2026-12-15")
        tracker.record_event(self.conn, "call booked", person_id=self.prof, at="2026-12-20")
        r = self.run_draft(self.prof, point="I especially enjoyed hearing about your fieldwork",
                           suggestions="and read the papers you sent")
        self.assertEqual(r.kind, "thank-you")
        self.assertEqual(r.problems, [])
        self.assertIn("I especially enjoyed hearing about your fieldwork.", self.text(r))


if __name__ == "__main__":
    unittest.main()


# ---------------------------------------------------------------- stage 5b additions

STAGE5B_FACTS = {"facts": FACTS["facts"] + [
    {"id": "edu-x", "text": "Example High School | Exampletown, 2019-2024", "source": "t", "allowed_uses": ["cv"],
     "status": "approved"},
    {"id": "zorblan-1", "text": "Built a Zorblan language corpus for refugee families.", "source": "t",
     "allowed_uses": ["outreach"], "status": "approved"},
]}
STAGE5B_PROFILE = {**PROFILE, "never_say": ["Zorblan"],
                   "shared": {"alma_mater": {"fact": "edu-x",
                                             "line": "As a fellow Example High graduate, I wanted to reach out."}}}


class Stage5b(OutreachBase):
    def setUp(self):
        super().setUp()
        self.facts.write_text(yaml.safe_dump(STAGE5B_FACTS, allow_unicode=True))
        self.profile.write_text(yaml.safe_dump(STAGE5B_PROFILE, allow_unicode=True))

    def facts_json(self, res):
        return json.loads(res.path.with_suffix(".facts.json").read_text(encoding="utf-8"))

    def test_recruiter_kind_and_no_banned_check(self):
        org = tracker.get_or_create_org(self.conn, "Big Example Co", hires_international="yes")
        rid = tracker.upsert_person(self.conn, "Rita Recruiter", org, role="University Recruiter",
                                    email="rita@example.com", is_recruiter=1)
        self.conn.commit()
        r = self.run_draft(rid, why="I saw your post about open positions for students")
        self.assertEqual(r.kind, "recruiter")
        self.assertIsNotNone(r.path)
        self.assertFalse([p for p in r.problems if "banned" in p], r.problems)
        self.assertIn("internship opportunities at Big Example Co", self.text(r))

    def test_shared_line_inserted_and_cited(self):
        r = self.run_draft(self.prof, why="I read your paper on mesh segmentation", shared="alma_mater")
        self.assertIn("studying Computer Science. As a fellow Example High graduate, I wanted to reach out.",
                      self.text(r))
        self.assertEqual(self.facts_json(r)["cited_not_quoted"], ["edu-x"])
        self.assertIn("edu-x", r.facts)

    def test_unknown_shared_signal_adds_nothing(self):
        r = self.run_draft(self.prof, why="I read your paper on mesh segmentation", shared="no_such_signal")
        self.assertIn("My name is Pat Example. I am a third-year", self.text(r))

    def test_no_shared_no_gap(self):
        r = self.run_draft(self.prof, why="I read your paper on mesh segmentation")
        self.assertIn("My name is Pat Example. I am a third-year", self.text(r))
        self.assertEqual(self.facts_json(r).get("cited_not_quoted", []), [])

    def test_never_say_in_typed_blocks(self):
        r = self.run_draft(self.prof, why="I loved the zorblan festival")
        self.assertTrue(r.blocked)
        self.assertIn("Zorblan", r.blocked[0])
        self.assertIsNone(r.path)
        self.assertFalse(list(self.out.glob("*.txt")) if self.out.exists() else [])

    def test_never_say_in_evidence_warns(self):
        r = self.run_draft(self.prof, why=outreach.EVIDENCE_WHY.format(title="Zorblan speech corpora"),
                           why_source="evidence")
        self.assertFalse(r.blocked)
        self.assertIsNotNone(r.path)
        self.assertTrue(any("Zorblan" in w for w in r.warnings), r.warnings)
        self.assertIn("CHECK FIRST", self.text(r))

    def test_never_say_ignores_org_name(self):
        org = tracker.get_or_create_org(self.conn, "Zorblan Foundation", hires_international="yes")
        pid = tracker.upsert_person(self.conn, "Lee Example", org, role="Director", email="lee@example.org")
        self.conn.commit()
        r = self.run_draft(pid, why="I read about your archive work")
        self.assertFalse(r.blocked)

    def test_fact_text_exempt(self):
        r = self.run_draft(self.prof, why="I read your paper on mesh segmentation", fact_ids=["zorblan-1"])
        self.assertFalse(r.blocked)
        self.assertIn("Zorblan language corpus", self.text(r))

    def test_evidence_why_template(self):
        self.assertEqual(outreach.EVIDENCE_WHY.format(title="A Title"), 'I came across your recent paper, "A Title".')


class FullSentenceFacts(OutreachBase):
    """A fact you wrote as a whole first-person sentence (e.g. 'At Example TV, I worked ...') is a credibility
    line as it is: never re-framed as 'I At Example TV ...'."""

    def setUp(self):
        super().setUp()
        facts = {"facts": FACTS["facts"] + [
            {"id": "outreach-example-tv", "text": "At Example TV, I worked as a project manager on language preservation.",
             "source": "t", "allowed_uses": ["outreach"], "status": "approved"}]}
        self.facts.write_text(yaml.safe_dump(facts, allow_unicode=True))
        self.profile.write_text(yaml.safe_dump({**PROFILE, "exclude": ["outreach-intro", "outreach-laidlaw",
                                                                       "outreach-sig-*", "profile-*"]},
                                               allow_unicode=True))

    def test_full_sentence_fact_used_verbatim(self):
        r = self.run_draft(self.alum, why="I read about your language preservation project", kind="inquiry")
        body = self.text(r)
        self.assertIn("At Example TV, I worked as a project manager on language preservation.", body)
        self.assertNotIn("I at Example TV", body)
        self.assertNotIn("I At Example TV", body)
