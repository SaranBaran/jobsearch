"""Tailor v3 Task 5: courses/skills per job, Google Docs slack, PhD filter, line fill, drafted facts.
Made-up facts and a synthetic template only."""
import json
import tempfile
import unittest
from unittest import mock
from pathlib import Path

import docx

from jobsearch import db
from jobsearch.agents import reviewer, tailor
from tests.test_tailor_tab import FACTS as TAB_FACTS, make_template

COURSES = ("Relevant Courses: Computer Systems, Computer Graphics, Deep Learning, Film Theory, Linear Algebra, "
           "Probability, Operating Systems, Ancient Greek Literature, Machine Learning, Data Structures, "
           "Algorithms, Computer Vision, Robotics, Discrete Math")
SKILLS = "Technical Skills: C, C++, Python, JavaScript (React, D3.js), OpenGL, Git"
EXTRA = f"""
  - {{id: edu-courses-all, text: "{COURSES}", source: s, allowed_uses: [cv], status: approved}}
  - {{id: skills-all, text: "{SKILLS}", source: s, allowed_uses: [cv], status: approved}}
  - {{id: draft-skills, text: "{SKILLS}", source: s, allowed_uses: [cv], status: pending}}
  - {{id: draft-1, text: "Wrote a cache library in C for a systems course.", source: "repo CachingIO",
     inferred: "language guessed from the repo", allowed_uses: [cv], status: pending}}
"""


class V3(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.facts = self.dir / "facts.yaml"
        self.facts.write_text(TAB_FACTS + EXTRA, encoding="utf-8")
        self.tpl = self.dir / "tpl.docx"
        make_template(self.tpl)

    def tearDown(self):
        if hasattr(self, "conn"):
            self.conn.close()            # Windows cannot delete an open file
        self.tmp.cleanup()

    def plan(self, bullets=("lab-1",), drafts=False):
        return tailor.Plan.model_validate({"drafts": drafts, "sections": [
            {"heading": "EDUCATION", "entries": [{"edu": "edu-uni", "details": ["edu-courses-all"]}]},
            {"heading": "RESEARCH & TECHNICAL EXPERIENCE", "entries": [{"role": "lab-role", "bullets": list(bullets)}]},
            {"heading": "SKILLS & INTERESTS", "entries": [{"line": "skills-all"}]}]})

    # ---- items: courses and skills
    def test_split_items_parentheses(self):
        self.assertEqual(tailor.split_items(SKILLS),
                         ("Technical Skills", ["C", "C++", "Python", "JavaScript (React, D3.js)", "OpenGL", "Git"]))

    def test_courses_pick_and_fit_one_line(self):
        p = tailor.select(self.plan(), "Graphics intern: computer graphics, computer vision, robotics.", self.facts)
        items = p.items["edu-courses-all"]
        self.assertEqual(items[:3], ["Computer Graphics", "Computer Vision", "Robotics"])
        all_items = tailor.split_items(COURSES)[1]
        self.assertTrue(set(items) <= set(all_items))
        self.assertLess(len(items), len(all_items))
        line = "Relevant Courses: " + ", ".join(items)
        self.assertLessEqual(tailor.text_width(line, 9), tailor.LINE_WIDTH_PT)

    def test_reorder_skills(self):
        p = tailor.select(self.plan(), "We use OpenGL and Python daily.", self.facts)
        self.assertEqual(p.items["skills-all"],
                         ["Python", "OpenGL", "C", "C++", "JavaScript (React, D3.js)", "Git"])

    def test_items_rendered_and_recorded(self):
        out = self.dir / "cv.docx"
        p = tailor.select(self.plan(), "We use OpenGL and Python daily.", self.facts)
        rec = tailor.render(p, out, self.facts, self.tpl)
        texts = [x.text for x in docx.Document(str(out)).paragraphs]
        self.assertIn("Technical Skills: Python, OpenGL, C, C++, JavaScript (React, D3.js), Git", texts)
        self.assertEqual(rec["items"]["skills-all"][0], "Python")

    def test_reviewer_items_check(self):
        flat = "Technical Skills: Python, OpenGL, C"
        self.assertTrue(reviewer._items_ok(SKILLS, ["Python", "OpenGL", "C"], flat))
        self.assertFalse(reviewer._items_ok(SKILLS, ["Python", "Rust"], "Technical Skills: Python, Rust"))
        self.assertFalse(reviewer._items_ok(SKILLS, ["Python", "OpenGL"], "Technical Skills: Python"))

    # ---- Google Docs slack
    def test_fit_needs_slack(self):
        p = tailor.select(self.plan(bullets=("lab-1",)), "x", self.facts)
        p.sections[1].entries[0].bullets = ["lab-1"]
        p.sections[1].entries[0].optional = True
        p.sections[0].entries[0].optional = True

        def counter(paths):            # plain versions always fit; slack copies fit from version 2 on
            return [1 if p.name.startswith("v") else (2 if int(p.stem[1:]) < 2 else 1) for p in paths]
        r = tailor.fit(p, self.dir / "cv.docx", self.facts, self.tpl, counter=counter)
        self.assertEqual(len(r["dropped"]), 2)
        # Owner, 2026-12-27: keep 4 spare lines as a Google Docs margin.
        self.assertEqual(r["slack_lines"], tailor.SLACK_LINES)
        self.assertEqual(tailor.SLACK_LINES, 4)
        self.assertTrue(r["slack_ok"])

    def test_fit_stops_counting_at_the_first_version_that_fits(self):
        """Versions are counted a few at a time, fullest first; the version kept is the first one that fits."""
        p = tailor.select(self.plan(bullets=("lab-1",)), "x", self.facts)

        def run(plain_from, slack_from):
            seen = []

            def counter(paths):
                seen.extend(paths)
                return [1 if int(x.stem[1:]) >= (plain_from if x.name.startswith("v") else slack_from) else 2
                        for x in paths]
            with mock.patch.object(tailor, "_drop_one", return_value="lab-1"):
                r = tailor.fit(p, self.dir / "cv.docx", self.facts, self.tpl, counter=counter, max_drops=19)
            return len(r["dropped"]), r["slack_ok"], r["pages"], len(seen)
        self.assertEqual(run(0, 0), (0, True, 1, 8))           # 4 of the 20 versions, each with its slack copy
        self.assertEqual(run(3, 5), (5, True, 1, 32))        # then the next 12
        self.assertEqual(run(6, 99), (6, False, 1, 40))        # none with room to spare: first plain fit
        self.assertEqual(run(99, 99), (19, False, 2, 40))      # nothing fits: the shortest one

    def test_render_slack_adds_lines(self):
        p = tailor.select(self.plan(), "x", self.facts)
        a, b = self.dir / "a.docx", self.dir / "b.docx"
        tailor.render(p, a, self.facts, self.tpl)
        tailor.render(p, b, self.facts, self.tpl, slack_lines=4)
        self.assertEqual(len(docx.Document(str(b)).paragraphs) - len(docx.Document(str(a)).paragraphs), 4)

    # ---- PhD / faculty filter
    def test_phd_refused(self):
        for t in ["Vision Researcher\nPhD required in computer vision.", "Postdoctoral researcher in graphics",
                  "Tenure-track assistant professor", "Candidates must be enrolled in a PhD program."]:
            self.assertTrue(tailor.is_phd_level(t), t)

    def test_phd_team_sentence_not_refused(self):
        for t in ["Research Intern\nNo PhD required.", "Research Intern\nThis role does not require a PhD.",
                  "Research Intern\nWork alongside PhD students and postdoctoral researchers.",
                  "Research Intern\nMentored by a postdoc.", "Research Intern\nSupervised by Assistant Professor X.",
                  "Join our team of PhDs and engineers as an intern.", "Undergraduate or PhD students welcome."]:
            self.assertFalse(tailor.is_phd_level(t), t)

    # ---- line fill and widows (Reviewer warnings)
    def test_line_fill(self):
        r, last = tailor.line_fill("Short bullet.")
        self.assertLess(r, 0.92)
        self.assertEqual(last, 2)

    def bullets_doc(self, texts):
        d = docx.Document()
        for t in texts:
            d.add_paragraph(t, style="List Bullet")
        path = self.dir / "b.docx"
        d.save(str(path))
        return path

    def test_line_fill_and_widow_warnings(self):
        words, text = "Built and tested a renderer".split(), ""
        while tailor.line_fill(text)[0] <= 1.0:               # grow until one word wraps to line 2
            text = (text + " " + words[len(text.split()) % len(words)]).strip()
        warns = reviewer.layout_warnings(self.bullets_doc(["Short bullet.", text]))
        codes = [w.code for w in warns]
        self.assertIn("line_fill", codes)
        self.assertIn("widow", codes)

    # ---- drafted (pending) facts
    def test_pending_rejected_without_drafts(self):
        with self.assertRaises(tailor.TailorError):
            tailor.render(self.plan(bullets=("lab-1", "draft-1")), self.dir / "cv.docx", self.facts, self.tpl)

    def test_pending_facts_listed_and_need_you(self):
        out = self.dir / "Ada_CV_Org.docx"
        p = tailor.select(self.plan(bullets=("lab-1", "draft-1"), drafts=True), "cache library in C", self.facts)
        r = tailor.fit(p, out, self.facts, self.tpl, counter=lambda ps: [1] * len(ps))
        self.assertEqual(r["pending_facts"], ["draft-1"])
        changes = out.with_suffix(".changes.md").read_text()
        self.assertIn("draft-1", changes)
        self.assertIn("Wrote a cache library in C", changes)
        self.assertIn("language guessed from the repo", changes)
        conn = self.conn = db.connect(self.dir / "app.db")
        db.migrate(conn)
        rep = reviewer.review(conn, out, check_pages=False, facts_path=self.facts)
        codes = [i.code for i in rep.blocking]
        self.assertIn("pending_fact", codes)
        self.assertNotIn("draft-1", [i.fact_id for i in rep.blocking if i.code == "fact_changed"])
        self.assertEqual(rep.verdict, "needs_you")

    def test_pending_items_reordered_not_flagged(self):
        out = self.dir / "cv2.docx"
        p = self.plan(drafts=True)
        p.sections[2].entries[0].line = "draft-skills"
        p = tailor.select(p, "We use OpenGL and Python daily.", self.facts)
        tailor.fit(p, out, self.facts, self.tpl, counter=lambda ps: [1] * len(ps))
        conn = self.conn = db.connect(self.dir / "app.db")
        db.migrate(conn)
        rep = reviewer.review(conn, out, check_pages=False, facts_path=self.facts)
        self.assertNotIn("draft-skills", [i.fact_id for i in rep.blocking if i.code == "fact_changed"])
        self.assertIn("draft-skills", [i.fact_id for i in rep.blocking if i.code == "pending_fact"])

    def test_fixer_keeps_base_path(self):
        from jobsearch.agents import reviewer_fix
        out = self.dir / "cv3.docx"
        p = tailor.select(self.plan(bullets=("lab-1",)), "x", self.facts)
        tailor.fit(p, out, self.facts, self.tpl, counter=lambda ps: [1] * len(ps), base_path="data/cv_base_cs.yaml",
                   layout="cs")
        tailor.save_plan(p, out.with_suffix(".plan.yaml"))
        rep = reviewer.Report(path=str(out), kind="cv", verdict="fail",
                              blocking=[reviewer.Item("fact_changed", "x", fixable=True, fact_id="lab-1")])
        from unittest import mock
        with mock.patch.object(tailor, "template_path", return_value=self.tpl):
            reviewer_fix.fix(None, out, rep, facts_path=self.facts, counter=lambda ps: [1] * len(ps))
        rec = json.loads(out.with_suffix(".facts.json").read_text())
        self.assertEqual((rec.get("base_path"), rec.get("layout")), ("data/cv_base_cs.yaml", "cs"))

    def test_own_template_ignored_under_tests(self):
        from unittest import mock
        from jobsearch.config import settings
        own = self.dir / "own.docx"
        make_template(own)
        cfg = dict(settings["tailor"], own_template=str(own))
        with mock.patch.dict(settings, {"tailor": cfg}):
            self.assertNotEqual(tailor.template_path(), own)     # unittest loaded: never the owner's CV
            self.assertEqual(tailor.template_path(allow_own=True), own)


if __name__ == "__main__":
    unittest.main()
