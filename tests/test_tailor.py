"""Tailor tests. Made-up facts only, written to a temp file (never data/facts.yaml).

Render tests use the template named in config/settings.toml (Brown's resume template in resources/)
and skip if it is missing. The rule tests (validation, selection, fitting) always run.
"""
import json
import tempfile
import unittest
from pathlib import Path

import docx
from docx.oxml.ns import qn

from jobsearch.agents import tailor
from jobsearch.agents.pagecheck import count_pdf_pages

FACTS = """
facts:
  - {id: profile-name, text: Pat Example, source: s, allowed_uses: [cv], status: approved}
  - {id: profile-contact-short, text: "(000) 000-0000 | pat@example.org | https://github.com/example",
     source: s, allowed_uses: [cv], status: approved}
  - {id: edu-uni, text: "Example University, B.S. in Computer Science | Exampletown | 2024–2028",
     source: s, allowed_uses: [cv], status: approved}
  - {id: edu-uni-courses, text: "Relevant Courses: Deep Learning, Computer Vision", source: s,
     allowed_uses: [cv], status: approved}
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
  - {id: film-role, text: "Film Projects, Director | Exampletown | Apr 2026 – Present Film A, Film B", source: s,
     allowed_uses: [cv], status: approved}
  - {id: skills-tech, text: "Technical Skills: Python, C", source: s, allowed_uses: [cv], status: approved}
  - {id: skills-lang, text: "Language: English", source: s, allowed_uses: [cv], status: approved}
  - {id: skills-lang-2, text: "basic German", source: s, allowed_uses: [cv], status: approved}
  - {id: draft-claim, text: "Won a prize.", source: s, allowed_uses: [cv], status: pending}
  - {id: email-only, text: "Wrote to many people.", source: s, allowed_uses: [outreach], status: approved}
"""

BASE = {
    "name": "profile-name", "contact": "profile-contact-short",
    "either_or": [{"when_job_matches": ["human rights", "nlp"], "use": ["proj-role", "proj-*"],
                   "otherwise": ["lab-side-db"]}],
    "sections": [
        {"heading": "EDUCATION", "entries": [{"edu": "edu-uni", "details": ["edu-uni-courses"]}]},
        {"heading": "RESEARCH & TECHNICAL EXPERIENCE", "entries": [
            {"role": "lab-role", "bullets": ["lab-2", "lab-1", "lab-3", "lab-side-db"], "max": 2},
            {"role": "proj-role", "bullets": ["proj-1"]},
            {"role": "film-role", "optional": True},
        ]},
        {"heading": "Skills & Interests", "entries": [
            {"line": "skills-tech"}, {"line": "skills-lang", "append": ["skills-lang-2"]}]},
    ],
}
CV_JOB = "Computer vision intern: 3D mesh segmentation research."
HR_JOB = "Human rights investigations: NLP for linking case documents."


class TailorRules(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.facts = Path(self.tmp.name) / "facts.yaml"
        self.facts.write_text(FACTS, encoding="utf-8")
        self.base = tailor.Plan.model_validate(BASE)

    def tearDown(self):
        self.tmp.cleanup()

    def plan_with(self, **changes):
        data = json.loads(json.dumps(BASE))
        data.pop("either_or")
        data["sections"][1]["entries"][0].update(changes)
        return tailor.Plan.model_validate(data)

    def test_pending_and_outreach_only_facts_rejected(self):
        for bad in ("draft-claim", "email-only", "no-such-fact"):
            with self.subTest(bad=bad), self.assertRaises(tailor.TailorError):
                tailor.validate(self.plan_with(bullets=["lab-1", bad]), self.facts)

    def test_bullet_must_sit_under_its_role(self):
        data = json.loads(json.dumps(BASE))
        data["sections"][1]["entries"][1]["bullets"] = ["proj-1", "lab-1"]   # lab-1 under the wrong role
        with self.assertRaisesRegex(tailor.TailorError, "lab-1: belongs under lab-role"):
            tailor.validate(tailor.Plan.model_validate(data), self.facts)

    def test_either_or_never_both(self):
        # base has proj-role AND lab-side-db: invalid until select() picks one side
        with self.assertRaisesRegex(tailor.TailorError, "either/or"):
            tailor.validate(self.base, self.facts)

    def test_select_resolves_either_or_by_job(self):
        cv = tailor.select(self.base, CV_JOB, self.facts)
        self.assertNotIn("proj-role", cv.fact_ids())
        hr = tailor.select(self.base, HR_JOB, self.facts)
        self.assertIn("proj-role", hr.fact_ids())
        self.assertNotIn("lab-side-db", hr.fact_ids())
        for p in (cv, hr):
            tailor.validate(p, self.facts)      # both now pass

    def test_select_ranks_and_caps_bullets(self):
        lab = tailor.select(self.base, CV_JOB, self.facts).sections[1].entries[0]
        self.assertEqual(len(lab.bullets), 2)
        self.assertNotIn("lab-2", lab.bullets)  # "reading group" has nothing to do with the job

    def test_heading_must_be_allowed(self):
        data = json.loads(json.dumps(BASE)); data.pop("either_or")
        data["sections"][0]["heading"] = "AWARD-WINNING RESEARCHER"
        with self.assertRaisesRegex(tailor.TailorError, "heading"):
            tailor.validate(tailor.Plan.model_validate(data), self.facts)

    def test_parse_role_and_trailing_subline(self):
        r = tailor.parse_role("Film Projects, Director | Exampletown | Apr 2026 – Present Film A, Film B")
        self.assertEqual((r["org"], r["title"], r["loc"], r["dates"], r["sub"]),
                         ("Film Projects", "Director", "Exampletown", "Apr 2026 – Present", "Film A, Film B"))
        r = tailor.parse_role("A Lab Member | Exampletown | Jan 2025– Jun 2026")
        self.assertEqual((r["org"], r["title"], r["dates"], r["sub"]), ("A Lab Member", "", "Jan 2025– Jun 2026", ""))

    def test_fit_keeps_fullest_version_that_fits(self):
        plan = tailor.select(self.base, CV_JOB, self.facts)
        # pretend: full plan 2 pages, one drop still 2, two drops 1 page, more drops also 1
        counter = lambda paths: [2, 2] + [1] * (len(paths) - 2)
        real, tailor.render = tailor.render, lambda p, out, *a, **k: {"job": p.job, "cv": "x", "facts": p.fact_ids()}
        try:            # no template needed: rendering is faked, only the drop/choose logic is tested
            r = tailor.fit(plan, Path(self.tmp.name) / "cv.docx", self.facts, counter=counter, slack_lines=0)
        finally:
            tailor.render = real
        self.assertEqual(r["pages"], 1)
        self.assertEqual(len(r["dropped"]), 2)
        self.assertEqual(r["dropped"][1], "film-role (whole entry)")   # bullets first, then optional entries

    def test_same_role_bullets_decay(self):
        plan = tailor.select(self.base, CV_JOB, self.facts)
        lab = plan.sections[1].entries[0].bullets
        self.assertLess(plan.scores[lab[1]], plan.scores[lab[0]])

    def test_count_pdf_pages(self):
        self.assertEqual(count_pdf_pages(b"<< /Type /Pages /Kids [1 0 R 2 0 R] /Count 2 >>"), 2)
        self.assertEqual(count_pdf_pages(b"<</Type/Page>> <</Type /Page>> <</Type/Pages>>"), 2)


@unittest.skipUnless(tailor.template_path().exists(), "template from [tailor] template not present")
class TailorRender(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.facts = Path(self.tmp.name) / "facts.yaml"
        self.facts.write_text(FACTS, encoding="utf-8")
        self.out = Path(self.tmp.name) / "cv.docx"
        plan = tailor.select(tailor.Plan.model_validate(BASE), HR_JOB, self.facts)
        self.record = tailor.render(plan, self.out, self.facts)
        self.doc = docx.Document(str(self.out))
        self.template = docx.Document(str(tailor.template_path()))

    def tearDown(self):
        self.tmp.cleanup()

    def texts(self):
        return [p.text for p in self.doc.paragraphs]

    def header(self):
        return [p.text for p in self.doc.sections[0].header.paragraphs]

    def test_text_is_verbatim_facts(self):
        t = self.texts()
        self.assertEqual(self.header()[:2], ["Pat Example",
                                             "(000) 000-0000 | pat@example.org | https://github.com/example"])
        self.assertEqual(t[0], "EDUCATION")
        self.assertIn("Designing an NLP pipeline to link documents about the same case.", t)
        self.assertIn("Language: English, basic German", t)
        self.assertIn("SKILLS & INTERESTS", t)                  # headings in capitals, as in Brown's
        self.assertIn("Relevant Courses: Deep Learning, Computer Vision", t)
        self.assertIn("Film A, Film B", t)                      # subline on its own italic line
        role = next(x for x in t if x.startswith("Example Vision Lab"))
        self.assertRegex(role, r"^Example Vision Lab, Research Assistant {2,}Exampletown, EX \| Feb 2026 – Present$")
        edu = next(x for x in t if x.startswith("Example University"))
        self.assertRegex(edu, r"^Example University, B\.S\. in Computer Science {2,}Exampletown \| 2024–2028$")

    def test_formatting_comes_from_template(self):
        # Same page setup, and every paragraph's properties equal some template paragraph's.
        s, ts = self.doc.sections[0], self.template.sections[0]
        self.assertEqual((s.left_margin, s.top_margin, s.page_width), (ts.left_margin, ts.top_margin, ts.page_width))
        tpl_ppr = {str(p._p.pPr.xml) if p._p.pPr is not None else "" for p in self.template.paragraphs}
        for p in self.doc.paragraphs:
            self.assertIn(str(p._p.pPr.xml) if p._p.pPr is not None else "", tpl_ppr, p.text[:40])

    def test_instruction_page_and_placeholders_gone(self):
        self.assertFalse(self.doc.sections[0].different_first_page_header_footer)
        everything = " ".join(self.texts() + self.header())
        for leftover in ("Lorum", "lorem", "Employer/Company", "Resume Template", "Tisch Center"):
            self.assertNotIn(leftover, everything)
        parts = {str(p.partname) for p in self.doc.part.package.iter_parts()}
        self.assertEqual(sum("header" in x for x in parts), 1)   # instruction header dropped

    def test_bullets(self):
        bullets = [p.text for p in self.doc.paragraphs if p._p.pPr is not None and p._p.pPr.numPr is not None]
        self.assertEqual(len(bullets), 3)   # 2 lab bullets (max) + 1 project bullet

    def test_citation_file(self):
        rec = json.loads(self.out.with_suffix(".facts.json").read_text())
        self.assertEqual(rec["facts"], self.record["facts"])
        self.assertIn("proj-1", rec["facts"])


if __name__ == "__main__":
    unittest.main()
