"""Tailor: the "tab" template shape (the owner's own CV format, item B v3 Task 3).

Uses a synthetic template built here with python-docx (made-up name and roles), never her CV file:
name and contact are body paragraphs (contact with hyperlinks), headings are Heading 1, and dates
sit on one tab + a right tab stop at 7.7".
"""
import tempfile
import unittest
from pathlib import Path

import docx
from docx.enum.text import WD_TAB_ALIGNMENT
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt

from jobsearch.agents import tailor

CONTACT = "(000) 000-0000 | ada@example.org | linkedin.com/in/ada | github.com/ada"
FACTS = f"""
facts:
  - {{id: profile-name, text: Ada Example, source: s, allowed_uses: [cv], status: approved}}
  - {{id: profile-contact-short, text: "{CONTACT}", source: s, allowed_uses: [cv], status: approved}}
  - {{id: other-contact, text: "(111) 111-1111 | someone@example.org", source: s, allowed_uses: [cv], status: approved}}
  - {{id: edu-uni, text: "Example University, B.S. in Computer Science | Exampletown, EX | 2024–2028",
     source: s, allowed_uses: [cv], status: approved}}
  - {{id: edu-courses, text: "Relevant Courses: Graphics, Deep Learning", source: s, allowed_uses: [cv], status: approved}}
  - {{id: lab-role, text: "Example Vision Lab, Research Assistant | Exampletown, EX | Feb 2026 – Present",
     source: s, allowed_uses: [cv], status: approved}}
  - {{id: long-role, text: "The Extremely Long Named Example Institute for Computational Studies of Things, Senior Research Assistant and Developer Lead | Exampletown, EX | Feb 2026 – Present",
     source: s, allowed_uses: [cv], status: approved}}
  - {{id: proj-role, text: "Generative Garden (Final Project), C++, Computer Graphics (CS 1230) | Example University | 2025–2026",
     source: s, allowed_uses: [cv], status: approved}}
  - {{id: lab-1, text: "Train segmentation models on 3D mesh datasets.", source: s, allowed_uses: [cv], status: approved}}
  - {{id: skills-tech, text: "Technical Skills: Python, C++", source: s, allowed_uses: [cv], status: approved}}
"""


def _tabbed(p):
    p.paragraph_format.tab_stops.add_tab_stop(Inches(7.7), WD_TAB_ALIGNMENT.RIGHT)


def _hyperlink(p, text, url):
    rid = p.part.relate_to(url, RT.HYPERLINK, is_external=True)
    h = OxmlElement("w:hyperlink")
    h.set(qn("r:id"), rid)
    r = OxmlElement("w:r")
    t = OxmlElement("w:t")
    t.text = text
    r.append(t)
    h.append(r)
    p._p.append(h)


def make_template(path: Path, heading=True):
    d = docx.Document()
    s = d.sections[0]
    s.left_margin = s.right_margin = Inches(0.4)
    s.top_margin = s.bottom_margin = Inches(0.1)
    n = d.add_paragraph()
    r = n.add_run("Ada Example")
    r.bold, r.font.size = True, Pt(14)
    c = d.add_paragraph()
    c.add_run("(000) 000-0000 | ").font.size = Pt(10)
    _hyperlink(c, "ada@example.org", "mailto:ada@example.org")
    c.add_run(" | ")
    _hyperlink(c, "linkedin.com/in/ada", "https://linkedin.com/in/ada")
    c.add_run(" | ")
    _hyperlink(c, "github.com/ada", "https://github.com/ada")

    def head(text):
        if heading:
            d.add_heading(text, level=1)
        else:
            d.add_paragraph(text)

    head("EDUCATION")
    e = d.add_paragraph()
    e.add_run("Example University, ").bold = True
    e.add_run("B.S. in Computer Science")
    e.add_run("\tExampletown, EX | 2024–2028").bold = True
    _tabbed(e)
    d.add_paragraph("Relevant Courses: Graphics").runs[0].font.size = Pt(9)
    head("RESEARCH & TECHNICAL EXPERIENCE")
    ro = d.add_paragraph()
    ro.add_run("Example Lab").bold = True
    ro.add_run(", ")
    ro.add_run("Research Assistant").italic = True
    ro.add_run("\tExampletown, EX | 2026")
    _tabbed(ro)
    d.add_paragraph("Did a thing.", style="List Bullet")
    d.add_paragraph("")                                    # a blank spacer, as older CVs have
    head("SKILLS & INTERESTS")
    sk = d.add_paragraph()
    sk.add_run("Technical Skills:").bold = True
    sk.add_run(" Python")
    d.save(str(path))


class TabTemplate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.tpl = self.dir / "tpl.docx"
        make_template(self.tpl)
        self.facts = self.dir / "facts.yaml"
        self.facts.write_text(FACTS, encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def plan(self, role="lab-role", contact="profile-contact-short"):
        return tailor.Plan.model_validate({"name": "profile-name", "contact": contact, "sections": [
            {"heading": "EDUCATION", "entries": [{"edu": "edu-uni", "details": ["edu-courses"]}]},
            {"heading": "RESEARCH & TECHNICAL EXPERIENCE", "entries": [{"role": role, "bullets": ["lab-1"]}]},
            {"heading": "SKILLS & INTERESTS", "entries": [{"line": "skills-tech"}]}]})

    def render(self, plan):
        out = self.dir / "cv.docx"
        tailor.render(plan, out, self.facts, self.tpl)
        return docx.Document(str(out))

    def test_shape_detected(self):
        self.assertEqual(tailor.template_shape(docx.Document(str(self.tpl))), "tab")
        brown = tailor.template_path()
        if brown.exists() and "Brown" in brown.name:
            self.assertEqual(tailor.template_shape(docx.Document(str(brown))), "brown")

    def test_role_uses_tab_stop(self):
        d = self.render(self.plan())
        p = next(p for p in d.paragraphs if p.text.startswith("Example Vision Lab"))
        self.assertEqual(p.text.count("\t"), 1)
        self.assertNotIn("   ", p.text)
        self.assertTrue(p.text.endswith("\tExampletown, EX | Feb 2026 – Present"))
        stops = [(round(t.position.inches, 2), t.alignment) for t in p.paragraph_format.tab_stops]
        self.assertEqual(stops, [(7.7, WD_TAB_ALIGNMENT.RIGHT)])
        e = next(p for p in d.paragraphs if p.text.startswith("Example University"))
        self.assertTrue(e.text.endswith("\tExampletown, EX | 2024–2028"))

    def test_long_role_splits(self):
        d = self.render(self.plan(role="long-role"))
        ps = [p.text for p in d.paragraphs]
        i = next(i for i, t in enumerate(ps) if t.startswith("The Extremely Long"))
        self.assertNotIn("\t", ps[i])
        self.assertTrue(ps[i + 1].startswith("Senior Research Assistant"))
        self.assertTrue(ps[i + 1].endswith("\tExampletown, EX | Feb 2026 – Present"))

    def test_contact_kept_with_links(self):
        d = self.render(self.plan())
        self.assertEqual(d.paragraphs[0].text, "Ada Example")
        self.assertEqual(len(d.paragraphs[1]._p.findall(qn("w:hyperlink"))), 3)
        with self.assertRaises(tailor.TailorError) as cm:
            self.render(self.plan(contact="other-contact"))
        self.assertIn("other-contact", str(cm.exception))

    def test_no_blank_paragraphs(self):
        d = self.render(self.plan())
        self.assertEqual([p for p in d.paragraphs if not p.text.strip()], [])

    def test_missing_prototype_errors(self):
        make_template(self.tpl, heading=False)
        with self.assertRaises(tailor.TailorError) as cm:
            self.render(self.plan())
        self.assertIn("heading", str(cm.exception))

    def test_project_head_three_parts(self):
        d = self.render(self.plan(role="proj-role"))
        p = next(p for p in d.paragraphs if p.text.startswith("Generative Garden"))
        runs = [(r.text, bool(r.bold), bool(r.italic)) for r in p.runs if r.text]
        self.assertEqual(runs[0], ("Generative Garden (Final Project)", True, False))
        self.assertIn((", C++, ", False, False), runs)
        self.assertIn(("Computer Graphics (CS 1230)", False, True), runs)
        self.assertTrue(p.text.endswith("\tExample University | 2025–2026"))

    def test_season_dates(self):
        for d in ["Fall 2026", "Spring 2026", "Summer 2025", "Winter 2024"]:
            r = tailor.parse_role(f"Some Project, CS 2470 final project | Example University | {d}")
            self.assertEqual((r["dates"], r["sub"]), (d, ""))

    def test_edu_with_pipe_in_degree(self):
        p = tailor.parse_edu("High School, SAT: 1540 | IELTS: 8.0 | Istanbul, Turkey | 2019–2024")
        self.assertEqual((p["school"], p["degree"], p["right"]),
                         ("High School", "SAT: 1540 | IELTS: 8.0", "Istanbul, Turkey | 2019–2024"))
        p = tailor.parse_edu("Example University, B.S. | Exampletown | 2024–2028")
        self.assertEqual((p["degree"], p["right"]), ("B.S.", "Exampletown | 2024–2028"))

    def test_own_template_preferred(self):
        from unittest import mock
        from jobsearch.config import settings
        own = self.dir / "own.docx"
        cfg = dict(settings["tailor"], own_template=str(own))
        with mock.patch.dict(settings, {"tailor": cfg}):
            self.assertNotEqual(tailor.template_path(allow_own=True), own)   # missing: Brown's template
            make_template(own)
            self.assertEqual(tailor.template_path(allow_own=True), own)


if __name__ == "__main__":
    unittest.main()
