"""Cover letter tests. Made-up facts and base plan in temp files; the real template and glue text.
Page counting is off here (it needs LibreOffice and ~10 s a letter); the CLI always checks pages."""
import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

import docx
import yaml

from jobsearch import db, tracker
from jobsearch.agents import coverletter

FACTS = """
facts:
  - {id: profile-name, text: Pat Example, source: s, allowed_uses: [cv], status: approved}
  - {id: profile-contact-short, text: "(000) 000-0000 | pat@example.org | https://github.com/example",
     source: s, allowed_uses: [cv], status: approved}
  - {id: edu-uni, text: "Example University, B.S. in Computer Science | Exampletown | 2024–2028",
     source: s, allowed_uses: [cv], status: approved}
  - {id: lab-role, text: "Example Vision Lab, Research Assistant | Exampletown, EX | Feb 2026 – Present",
     source: s, allowed_uses: [cv], status: approved}
  - {id: lab-1, text: "Train segmentation models on 3D mesh datasets.", source: s, allowed_uses: [cv], status: approved}
  - {id: lab-2, text: "Organize the weekly reading group.", source: s, allowed_uses: [cv], status: approved}
  - {id: lab-3, text: "Run experiments on the cluster for mesh segmentation.", source: s, allowed_uses: [cv], status: approved}
  - {id: lab-side-db, text: "Co-lead design of a planned case database.", source: s, allowed_uses: [cv], status: approved}
  - {id: proj-role, text: "The Example Project, Researcher | Exampletown | Nov 2026 – Present", source: s,
     allowed_uses: [cv], status: approved}
  - {id: proj-1, text: "Designing an NLP pipeline to link documents about the same case.", source: s,
     allowed_uses: [cv], status: approved}
  - {id: proj-2, text: "Targets: 150 coded cases.", source: s, allowed_uses: [cv], status: approved}
  - {id: shop-role, text: "Example Shop, Developer | Exampletown | 2025", source: s, allowed_uses: [cv], status: approved}
  - {id: shop-1, text: "Built a web store in React.", source: s, allowed_uses: [cv], status: approved}
  - {id: shop-2, text: "Won a prize nobody approved.", source: s, allowed_uses: [cv], status: pending}
"""
BASE = {
    "name": "profile-name", "contact": "profile-contact-short",
    "either_or": [{"when_job_matches": ["human rights", "nlp"], "use": ["proj-role", "proj-*"],
                   "otherwise": ["lab-side-db"]}],
    "sections": [
        {"heading": "EDUCATION", "entries": [{"edu": "edu-uni"}]},
        {"heading": "EXPERIENCE", "entries": [
            {"role": "lab-role", "bullets": ["lab-2", "lab-1", "lab-3", "lab-side-db"]},
            {"role": "proj-role", "bullets": ["proj-1", "proj-2"]},
            {"role": "shop-role", "bullets": ["shop-1", "shop-2"]},
        ]},
    ],
}
CV_JOB = "Computer vision intern: 3D mesh segmentation research on a cluster."
HR_JOB = "Human rights investigations: NLP for linking case documents."


class Cover(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.facts = d / "facts.yaml"
        self.facts.write_text(FACTS, encoding="utf-8")
        self.base = d / "base.yaml"
        self.base.write_text(yaml.safe_dump(BASE))
        self.out = d / "letter.docx"

    def tearDown(self):
        self.tmp.cleanup()

    def make(self, job=CV_JOB, **kw):
        kw.setdefault("org", "Example Lab")
        kw.setdefault("position", "Research Intern position")
        return coverletter.make(job, self.out, facts_path=self.facts, base_path=self.base,
                                today=date(2026, 12, 23), check_pages=False, **kw)

    def texts(self):
        return [p.text for p in docx.Document(str(self.out)).paragraphs]

    def test_brown_structure(self):
        self.make(why="Your lab's mesh work is close to mine", to="Dr. Ada Lopez")
        t = self.texts()
        self.assertEqual(t[:5], ["December 23, 2026", "Dr. Ada Lopez", "Example Lab", "", "Dear Dr. Ada Lopez,"])
        self.assertEqual(t[5], "I am writing to apply for the Research Intern position at Example Lab. "
                               "Your lab's mesh work is close to mine.")
        self.assertEqual(t[6], "As a Research Assistant at Example Vision Lab, I run experiments on the cluster "
                               "for mesh segmentation. I also train segmentation models on 3D mesh datasets.")
        self.assertIn("available to discuss my qualifications in an interview", t[-3])
        self.assertIn("pat@example.org or (000) 000-0000", t[-3])
        self.assertEqual(t[-2:], ["Sincerely,", "Pat Example"])
        hdr = [p.text for p in docx.Document(str(self.out)).sections[0].header.paragraphs]
        self.assertEqual(hdr[0], "Pat Example")

    def test_formatting_only_from_template(self):
        self.make(why="x")
        tpl = docx.Document(str(coverletter.ROOT / "templates" / "cover_letter.docx"))
        tpl_ppr = {str(p._p.pPr.xml) if p._p.pPr is not None else "" for p in tpl.paragraphs}
        for p in docx.Document(str(self.out)).paragraphs:
            self.assertIn(str(p._p.pPr.xml) if p._p.pPr is not None else "", tpl_ppr, p.text[:40])
        out = docx.Document(str(self.out)).sections[0]
        self.assertEqual(out.left_margin, tpl.sections[0].left_margin)

    def test_either_or_and_ing_bullets(self):
        r = self.make(HR_JOB, why="x")
        body = " ".join(self.texts())
        self.assertIn("As a Researcher at The Example Project, I am designing an NLP pipeline", body)
        self.assertNotIn("Targets", body)                     # not a sentence: never used
        self.assertNotIn("lab-side-db", r.facts)              # either/or: project role used instead

    def test_never_pending(self):
        r = self.make("web store React developer prize", why="x")
        self.assertNotIn("nobody approved", " ".join(self.texts()))
        self.assertNotIn("shop-2", r.facts)

    def test_role_override_and_citations(self):
        r = self.make(why="x", roles=["shop-role", "lab-role"], relate=["That is the kind of work your team does"])
        t = self.texts()
        self.assertEqual(t[5], "As a Developer at Example Shop, I built a web store in React. "
                               "That is the kind of work your team does.")
        rec = json.loads(self.out.with_suffix(".facts.json").read_text())
        self.assertEqual(rec["facts"][:4], ["profile-name", "profile-contact-short", "shop-role", "lab-role"])

    def test_missing_why_and_flowery_flagged(self):
        r = self.make()
        self.assertTrue(any("WHY THIS JOB" in p for p in r.problems))
        r = self.make(why="I am passionate about your groundbreaking work")
        self.assertTrue(any("passionate" in p and "groundbreaking" in p for p in r.problems))

    def test_work_auth_warning(self):
        conn = db.connect(":memory:")
        db.migrate(conn)
        tracker.get_or_create_org(conn, "Example Lab")         # policy unknown
        r = self.make(why="x", conn=conn)
        self.assertTrue(any("Work authorization" in w for w in r.warnings))
        r = self.make(why="x", conn=conn, org="Unknown Org")
        self.assertTrue(any("not in the tracker" in w for w in r.warnings))


if __name__ == "__main__":
    unittest.main()
