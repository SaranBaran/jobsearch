"""Cover letter tests. Made-up facts and base plan in temp files; the real template and glue text.
Page counting is off here (it needs LibreOffice and ~10 s a letter); the CLI always checks pages."""
import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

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

    def auto_why(self, reply, job=CV_JOB, **kw):
        return coverletter.auto_why(job, reply, facts_path=self.facts, base_path=self.base, **kw)

    def test_how_long_a_title_was_held_stays_out_of_the_letter(self):
        text = {"r": "Example Center, Lead (4 mnt) Coordinator (6 mnt) | Town | 2026", "b": "Built a site"}
        self.assertEqual(coverletter.paragraph(coverletter.Block("r", ["b"], 1.0, []), 1, text), "As a Lead and Coordinator at Example Center, I built a site.")
        text["r"] = "Example TV, Manager (1 yr 5 mnt) | Town | 2026"
        self.assertTrue(coverletter.paragraph(coverletter.Block("r", ["b"], 1.0, []), 1, text).startswith("As a Manager at Example TV, "))

    def test_letters_name_laidlaw_and_reach_out_messages_do_not(self):
        """Owner decision 2026-12-31."""
        from jobsearch.agents import outreach
        role = "Example Archive, Laidlaw Scholar & Research Fellow (4 mnt) | Town | 2026"
        self.assertEqual(coverletter.paragraph(coverletter.Block("x-role", ["b"], 1.0, []), 1, {"x-role": role, "b": "Built a site"}),
                         "As a Laidlaw Scholar & Research Fellow at Example Archive, I built a site.")
        self.assertEqual(outreach.frame("x-1", "Built a site", {"x-role": role}), "As a Research Fellow at Example Archive, I built a site.")
        self.assertTrue(coverletter.usable_bullet("Wrote a technical report on the system as part of the Laidlaw program"))

    def test_a_whole_letter_and_its_review_accept_the_shortened_title(self):
        from jobsearch.agents import reviewer
        self.facts.write_text(FACTS.replace("Example Vision Lab, Research Assistant |", "Example Vision Lab, Laidlaw Scholar & Research Assistant (4 mnt) |"), encoding="utf-8")
        self.make(why="I like meshes.")
        letter = " ".join(p.text for p in docx.Document(str(self.out)).paragraphs)
        self.assertIn("As a Laidlaw Scholar & Research Assistant at Example Vision Lab, ", letter)
        fact = "Example Vision Lab, Laidlaw Scholar & Research Assistant (4 mnt) | Exampletown, EX | 2026"
        self.assertTrue(reviewer._fact_present("lab-role", fact, letter, "cover"))
        self.assertFalse(reviewer._fact_present("lab-role", fact, letter, "cv"))                     # a CV shows the title as it is
        self.assertFalse(reviewer._fact_present("lab-role", fact.replace("Research Assistant", "Lab Director"), letter, "cover"))

    def use_topics(self, topics):
        base = json.loads(json.dumps(BASE))
        base["sections"][1]["entries"][2]["topics"] = topics        # shop-role: the weakest word match
        self.base.write_text(yaml.safe_dump(base))

    def first_role(self, job):
        return coverletter.choose_blocks(job, self.facts, self.base)[0].role

    def test_role_on_the_jobs_topic_beats_a_better_word_match(self):
        self.use_topics(["human rights", "forensic"])
        job = "Human rights and forensic work. Segmentation of 3D mesh datasets on a cluster."
        self.assertEqual(self.first_role(job), "shop-role")

    def test_one_topic_word_in_passing_does_not_change_the_order(self):
        self.use_topics(["human rights", "forensic"])
        self.assertEqual(self.first_role("Forensic 3D mesh segmentation on a cluster."), "lab-role")

    MESH_JOB = "Train models for 3D mesh segmentation on datasets."      # lab-1 is the best fact for it
    REPLY = "DETAIL: The problem of cutting 3D meshes into parts.\nHELP: to test new models on real scans"

    def test_auto_why_is_her_reason_her_story_and_what_she_would_help_with(self):
        got = self.auto_why(self.REPLY, self.MESH_JOB, org="Org A")
        self.assertIn("the problem of cutting 3D meshes into parts", got)
        self.assertIn("At Example Vision Lab, I train segmentation models on 3D mesh datasets.", got)
        self.assertIn("test new models on real scans", got)
        self.assertNotIn("to to ", got)
        self.assertNotIn("$", got)
        self.assertNotIn("DETAIL", got)

    def test_auto_why_reads_differently_for_different_orgs(self):
        self.assertGreater(len({self.auto_why(self.REPLY, org=o).split(" ")[0:3][-1] for o in ("A", "B", "C", "D", "E", "F")}), 1)

    def test_auto_why_next_turn_is_another_wording_of_the_same_things(self):
        got = [self.auto_why(self.REPLY, self.MESH_JOB, org="Org A", turn=n) for n in range(5)]
        self.assertEqual(len(set(got[:4])), 4)
        self.assertEqual(got[4], got[0])
        for x in got:
            self.assertIn("the problem of cutting 3D meshes into parts", x)

    def test_auto_why_is_empty_when_a_blank_is_missing_or_about_the_applicant(self):
        for bad in ("The role studies meshes.", "DETAIL: meshes", "HELP: test models",
                    "DETAIL: my degree in law\nHELP: test models", "DETAIL: meshes\nHELP: use my law degree"):
            self.assertEqual(self.auto_why(bad, org="Org A"), "", bad)

    def test_a_usable_answer_is_not_thrown_away_over_one_word(self):
        """The owner saw "The local model gave no suggestion" because the posting said "our sales team"."""
        got = self.auto_why("**DETAIL:** the tools for our sales team\nHELP\nbuild and test your builds", org="Org A")
        self.assertIn("the tools for the sales team", got)
        self.assertIn("build and test the builds", got)
        self.assertEqual(self.auto_why("DETAIL:\nHELP: test models", org="Org A"), "")

    def test_auto_why_tells_the_short_form_of_a_long_fact(self):
        self.facts.write_text(FACTS.replace("Train segmentation models on 3D mesh datasets.",
            "Train segmentation models on 3D mesh datasets (e.g., scans), collaborating with a team on tools."), encoding="utf-8")
        got = self.auto_why(self.REPLY, self.MESH_JOB, org="Org A")
        self.assertIn("I train segmentation models on 3D mesh datasets.", got)
        self.assertNotIn("collaborating", got)

    def test_auto_why_tells_the_fact_that_is_on_the_jobs_topic(self):
        base = json.loads(json.dumps(BASE))
        base["sections"][1]["entries"][0]["topics"] = ["weekly", "reading group"]
        self.base.write_text(yaml.safe_dump(base))
        got = self.auto_why(self.REPLY, "3D mesh segmentation with a weekly reading group.", org="Org A")
        self.assertIn("I organize the weekly reading group.", got)

    def story(self, status):
        self.facts.write_text(FACTS + f"""  - {{id: lab-story, text: "At the vision lab, I teach models to find the parts of a 3D object.",
     source: s, allowed_uses: [cv], status: {status}}}
""", encoding="utf-8")
        return self.auto_why(self.REPLY, self.MESH_JOB, org="Org A")

    def test_auto_why_tells_her_approved_story_of_the_role_and_only_that(self):
        got = self.story("approved")
        self.assertIn("At the vision lab, I teach models to find the parts of a 3D object.", got)
        self.assertNotIn("Example Vision Lab", got)
        self.assertNotIn("Example Shop", got)          # one story, not a list

    def test_letter_moves_on_to_other_roles_when_the_opening_told_a_story(self):
        why = self.story("approved")
        self.make(self.MESH_JOB, why=why, why_source="llm")
        body = " ".join(self.texts())
        self.assertIn("find the parts of a 3D object", body)
        self.assertNotIn("Example Vision Lab", body)       # its bullets would say the same thing again
        self.assertIn("Example Shop", body)

    def test_project_story(self):
        """For "your biggest technical achievement": her approved story, one the Why hasn't told, nothing only planned."""
        self.story("approved")
        tell = lambda why="": coverletter.project_story("computer vision, 3D objects", why, facts_path=self.facts, base_path=self.base)
        self.assertIn("find the parts", tell())
        self.assertIn("find the parts", tell("I like it. " + tell()))       # her only story: better twice than an empty box
        self.facts.write_text(self.facts.read_text().replace("I teach models", "I am planning models"))
        self.assertEqual(tell(), "")
        self.story("pending")
        self.assertEqual(tell(), "")

    def test_project_story_changes_only_for_one_that_fits_nearly_as_well(self):
        text = [mock.Mock(id=f"{x}-story", text=f"I built {x}.") for x in "ab"]
        for score, want in ((9, "I built b."), (5, "I built a.")):
            blocks = [mock.Mock(role="a-role", score=10), mock.Mock(role="b-role", score=score)]
            with mock.patch.object(coverletter, "choose_blocks", return_value=blocks), \
                    mock.patch.object(coverletter.factbank, "approved_facts", return_value=text):
                self.assertEqual(coverletter.project_story("job", "Hello. I built a."), want)

    def test_project_story_prefers_the_projects_she_did(self):
        """Approved "project-story-<kind>" facts win over a role's story; the job's words choose the kind."""
        def add(status):
            self.story("approved")
            self.facts.write_text(self.facts.read_text() + "".join(
                f"  - {{id: project-story-{k}, text: 'I made {k}.', source: s, allowed_uses: [cv], status: {status}}}\n"
                for k in ("graphics", "learning", "rights")))
        tell = lambda job: coverletter.project_story(job, "", facts_path=self.facts, base_path=self.base)
        add("approved")
        for job, want in (("Rendering and 3D graphics intern", "graphics"), ("Research on language models", "learning"),
                          ("Human rights investigations", "rights"), ("Summer intern", "learning")):
            self.assertEqual(tell(job), f"I made {want}.", job)
        self.facts.write_text(self.facts.read_text() + "  - {id: project-story-lab, text: 'I work in a lab.', source: s, allowed_uses: [cv], status: approved}\n")
        self.assertEqual(tell("Rendering and 3D graphics intern"), "I made graphics. I work in a lab.")
        self.assertEqual(tell("Research on language models"), "I made learning.")      # the lab only where it fits the job
        self.assertEqual(tell("Security and machine learning, some C++"), "I made learning.")        # one word is not a fit
        self.facts.write_text(self.facts.read_text().replace("I made learning.', source: s, allowed_uses: [cv], status: approved",
                                                             "I made learning.', source: s, allowed_uses: [cv], status: pending"))
        self.assertIn("find the parts", tell("Summer intern"))             # no kind fits: not just any project
        add("pending")
        self.assertIn("find the parts", tell("Rendering and 3D graphics intern"))

    def test_auto_why_on_a_topic_job_tells_lab_and_coursework_together(self):
        """A job on one of the topics in why_stories gets those approved facts, not the one role that shares most words."""
        self.story("approved")
        stories = Path(self.tmp.name) / "why.yaml"
        stories.write_text(yaml.safe_dump({"graphics": [{"fact": "lab-story"}, {"lead": "In my graphics course, I", "fact": "shop-1"},
                                                        {"lead": "Also, I", "fact": "shop-2"}]}))
        tell = lambda job: self.auto_why(self.REPLY, job, org="Org A", stories_path=stories)
        got = tell("Robotics simulation intern: computer vision and rendering in C++. Human rights NLP.")
        self.assertIn("I teach models to find the parts of a 3D object. In my graphics course, I built a web store in React.", got)
        self.assertNotIn("prize", got)                                    # that fact is not approved
        self.assertNotIn("web store", tell("Office manager, some robotics."))       # one word is not a topic
        self.assertNotIn("web store", self.auto_why(self.REPLY, "Robotics and rendering", org="Org A", stories_path=stories.with_name("none")))

    def test_a_game_job_gets_the_game_stories_not_the_graphics_ones(self):
        self.story("approved")
        stories = Path(self.tmp.name) / "why.yaml"
        stories.write_text(yaml.safe_dump({"graphics": [{"fact": "lab-story"}], "games": [{"lead": "In game jams, I", "fact": "shop-1"}]}))
        tell = lambda job: self.auto_why(self.REPLY, job, org="Org A", stories_path=stories)
        self.assertIn("In game jams, I built a web store in React.", tell("Junior game developer: Unity and C#, mobile games."))
        self.assertIn("find the parts", tell("Robotics simulation and rendering in C++, some Unity."))
        self.assertNotIn("In game jams", tell("Teams: Databases, Mobile Development, Game Development."))      # one area of many
        self.assertIn("In game jams", tell("We make games. You help with game development."))

    def test_a_broken_why_stories_file_is_named(self):
        stories = Path(self.tmp.name) / "why.yaml"
        for bad in ("graphics: [", "graphics:\n  - {lead: x}", "graphics:\n  - lab-story", "- a"):
            stories.write_text(bad)
            with self.assertRaisesRegex(coverletter.CoverError, "why.yaml", msg=bad):
                self.auto_why(self.REPLY, "Robotics and rendering in C++", org="Org A", stories_path=stories)

    def test_auto_why_never_tells_a_story_she_has_not_approved(self):
        self.assertNotIn("find the parts", self.story("pending"))

    def test_auto_why_leaves_out_brackets_in_an_org_name(self):
        self.facts.write_text(FACTS.replace("The Example Project,", "The Example Project (a lab project),"), encoding="utf-8")
        self.assertIn("At The Example Project, I", self.auto_why(self.REPLY, HR_JOB, org="Org A"))

    def test_letter_does_not_repeat_the_fact_told_in_the_opening(self):
        why = self.auto_why(self.REPLY, self.MESH_JOB, org="Org A")
        self.make(self.MESH_JOB, why=why, why_source="llm")
        self.assertEqual(" ".join(self.texts()).lower().count("train segmentation models on 3d mesh"), 1)

    def test_focus_keeps_the_intro_and_jumps_to_the_role_section(self):
        text = "Org studies light.\n" + "Benefits and perks. " * 200 + "\nAbout the role\nBuild a laser map.\n" + "x " * 3000
        got = coverletter.focus(text)
        self.assertIn("Org studies light.", got)
        self.assertIn("Build a laser map.", got)
        self.assertGreater(len(got), 1500)                 # far enough to reach the tasks under a long introduction
        self.assertLess(len(got), 1700)
        self.assertLessEqual(len(coverletter.focus("word " * 2000)), 1000)

    def test_focus_takes_the_start_when_there_is_no_role_heading(self):
        self.assertEqual(coverletter.focus("Short posting."), "Short posting.")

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
