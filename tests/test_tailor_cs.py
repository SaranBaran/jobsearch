"""Tailor CS layout rules (item B): section keep, trim_first, either/or min_hits, drop order.
Made-up facts only, written to a temp file."""
import json
import tempfile
import unittest
from pathlib import Path

from jobsearch.agents import tailor


def _fact(fid, text):
    return f'  - {{id: {fid}, text: "{text}", source: s, allowed_uses: [cv], status: approved}}\n'


FACTS = "facts:\n" + "".join([
    _fact("profile-name", "Pat Example"),
    _fact("profile-contact-short", "pat@example.org"),
    _fact("edu-uni", "Example University, B.S. | Exampletown | 2024–2028"),
    # projects: role line + bullets
    _fact("ray-role", "Ray Tracer (C++), CS 100 | Fall 2025"),
    _fact("ray-1", "Recursive ray tracing with shadows and reflections in C++."),
    _fact("ray-2", "Acceleration structure for fast ray intersection on meshes."),
    _fact("ray-3", "Texture mapping and anti aliasing for rendered scenes."),
    _fact("cake-role", "Cake Site (HTML), Personal | Spring 2025"),
    _fact("cake-1", "Recipe pages for a bakery website."),
    _fact("cake-2", "Order form for cakes and pastries."),
    _fact("cake-3", "Photo gallery of bakery products."),
    _fact("nn-role", "Neural Net Library (Python), CS 200 | Spring 2026"),
    _fact("nn-1", "Built dense layers and backpropagation from scratch for training neural networks."),
    _fact("gl-role", "Real-time Renderer (OpenGL), CS 100 | Fall 2025"),
    _fact("gl-1", "Real-time rendering pipeline with shaders and shadow mapping."),
    _fact("both-role", "Graphics Projects (C++), CS 100 | Fall 2025"),
    _fact("both-1", "Ray tracer and real-time renderer for coursework scenes."),
    # research roles
    _fact("lab-role", "Vision Lab, Research Assistant | Exampletown, EX | Feb 2026 – Present"),
    _fact("lab-1", "Train segmentation models on 3D meshes for rendering research."),
    _fact("lab-2", "Organize the weekly reading group."),
    _fact("lab-3", "Run cluster experiments for mesh segmentation."),
    _fact("ngo-role", "Example NGO, Intern | Exampletown, EX | Jun 2025 – Aug 2025"),
    _fact("ngo-1", "Wrote donor reports."),
    _fact("shop-role", "Example Shop, Clerk | Exampletown, EX | Jan 2024 – May 2024"),
    _fact("shop-1", "Helped customers at the counter."),
    _fact("film-role", "Film Projects, Director | Exampletown | Apr 2026 – Present"),
    _fact("film-1", "Directed a short documentary film."),
    _fact("paper-role", "Campus Paper, Writer | Exampletown | Sep 2024 – Present"),
    _fact("paper-1", "Wrote features on campus rendering and graphics research."),
])

GFX = ["rendering", "opengl", "shader", "gpu", "ray tracing"]


def plan(sections, either_or=()):
    return tailor.Plan.model_validate({"name": "profile-name", "contact": "profile-contact-short",
                                       "sections": sections, "either_or": list(either_or)})


class CsLayoutRules(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.facts = Path(self.tmp.name) / "facts.yaml"
        self.facts.write_text(FACTS, encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def ids(self, p):
        return p.fact_ids()

    # ---- either/or min_hits
    def gfx_plan(self, min_hits=None):
        g = {"when_job_matches": GFX, "use": ["ray-*", "gl-*"], "otherwise": ["both-*"]}
        if min_hits is not None:
            g["min_hits"] = min_hits
        return plan([{"heading": "PROJECTS", "entries": [
            {"role": "ray-role", "bullets": ["ray-1"]}, {"role": "gl-role", "bullets": ["gl-1"]},
            {"role": "both-role", "bullets": ["both-1"]}]}], [g])

    def test_min_hits_either_or(self):
        two = "Rendering engineer working with OpenGL."
        three = "Rendering engineer: OpenGL, shader and GPU work."
        p = tailor.select(self.gfx_plan(3), two, self.facts)
        self.assertIn("both-role", self.ids(p))
        self.assertNotIn("ray-role", self.ids(p))
        p = tailor.select(self.gfx_plan(3), three, self.facts)
        self.assertIn("ray-role", self.ids(p))
        self.assertNotIn("both-role", self.ids(p))
        p = tailor.select(self.gfx_plan(), "We use OpenGL.", self.facts)   # default: one hit is enough
        self.assertIn("ray-role", self.ids(p))

    def test_keyword_count_distinct(self):
        self.assertEqual(tailor.keyword_count("OpenGL, OpenGL and a shader", GFX), 2)

    # ---- keep
    def research(self, keep=None):
        s = {"heading": "RESEARCH", "entries": [
            {"role": "shop-role", "bullets": ["shop-1"]},
            {"role": "lab-role", "bullets": ["lab-1", "lab-2", "lab-3"]},
            {"role": "ngo-role", "bullets": ["ngo-1"]},
            {"role": "paper-role", "bullets": ["paper-1"]},
            {"role": "film-role", "bullets": ["film-1"]}]}
        if keep is not None:
            s["keep"] = keep
        return s

    def test_keep_top_entries_by_match(self):
        job = "Research intern: 3D mesh segmentation, rendering and graphics research, write reports."
        p = tailor.select(plan([self.research(keep=3)]), job, self.facts)
        roles = [e.role for e in p.sections[0].entries]
        self.assertEqual(len(roles), 3)
        self.assertIn("lab-role", roles)
        self.assertIn("paper-role", roles)
        self.assertNotIn("shop-role", roles)
        # base order kept
        self.assertEqual(roles, [r for r in ["shop-role", "lab-role", "ngo-role", "paper-role", "film-role"] if r in roles])

    def test_keep_more_than_present(self):
        s = {"heading": "PROJECTS", "keep": 4, "entries": [
            {"role": "ray-role", "bullets": ["ray-1"]}, {"role": "cake-role", "bullets": ["cake-1"]}]}
        p = tailor.select(plan([s]), "anything", self.facts)
        self.assertEqual(len(p.sections[0].entries), 2)

    def test_either_or_before_keep(self):
        # either/or picks ray (use side, job mentions rendering) and drops both-role; keep then ranks ray out.
        g = {"when_job_matches": ["rendering"], "use": ["ray-*"], "otherwise": ["both-*"]}
        s = {"heading": "PROJECTS", "keep": 1, "entries": [
            {"role": "ray-role", "bullets": ["ray-3"]},          # weak match
            {"role": "both-role", "bullets": ["both-1"]},
            {"role": "nn-role", "bullets": ["nn-1"]}]}           # strong match
        job = "Rendering team: neural networks, dense layers, backpropagation, training."
        p = tailor.select(plan([s], [g]), job, self.facts)
        ids = self.ids(p)
        self.assertIn("nn-role", ids)
        self.assertNotIn("ray-role", ids)
        self.assertNotIn("both-role", ids)      # the losing side never comes back

    # ---- trim_first and drop order
    def cs_plan(self):
        return plan([
            {"heading": "PROJECTS", "trim_first": True, "entries": [
                {"role": "ray-role", "bullets": ["ray-1", "ray-2", "ray-3"], "optional": True},
                {"role": "cake-role", "bullets": ["cake-1", "cake-2", "cake-3"], "optional": True}]},
            {"heading": "RESEARCH", "entries": [
                {"role": "lab-role", "bullets": ["lab-1", "lab-2", "lab-3"]}]},
            {"heading": "WRITING", "entries": [
                {"role": "paper-role", "bullets": ["paper-1"], "optional": True}]},
        ])

    def test_trim_first_lowest_project(self):
        job = "Graphics research: ray tracing, rendering, meshes, shadows, reflections, segmentation."
        p = tailor.select(self.cs_plan(), job, self.facts)
        drops = [tailor._drop_one(p) for _ in range(6)]
        # v3 rule: the bottom-most project holding the most bullets loses one, so counts never increase
        # going down: 3,3 -> 3,2 -> 2,2 -> 2,1 -> 1,1; then research.
        self.assertEqual([d.split("-")[0] for d in drops], ["cake", "ray", "cake", "ray", "lab", "lab"])

    def test_no_project_below_one_bullet(self):
        p = tailor.select(self.cs_plan(), "ray tracing rendering", self.facts)
        for _ in range(6):
            tailor._drop_one(p)
        projects = p.sections[0].entries
        self.assertEqual([len(e.bullets) for e in projects], [1, 1])

    def test_drop_whole_entries_order(self):
        job = "Graphics research: ray tracing, rendering, meshes, shadows, reflections, segmentation."
        p = tailor.select(self.cs_plan(), job, self.facts)
        for _ in range(6):                      # everything down to one bullet
            tailor._drop_one(p)
        self.assertEqual(tailor._drop_one(p), "paper-role (whole entry)")   # last section first
        self.assertEqual(tailor._drop_one(p), "cake-role (whole entry)")    # then the weakest project
        self.assertEqual([e.role for e in p.sections[0].entries], ["ray-role"])

    def test_plain_plan_drops_lowest_score_first(self):
        # no new keys: the first drop is still the lowest-scored bullet among multi-bullet entries
        p = plan([{"heading": "RESEARCH", "entries": [
            {"role": "lab-role", "bullets": ["lab-1", "lab-2", "lab-3"]}]}])
        p = tailor.select(p, "mesh segmentation cluster experiments", self.facts)
        low = min(p.sections[0].entries[0].bullets, key=lambda b: p.scores[b])
        self.assertEqual(tailor._drop_one(p), low)


class SectionRules(unittest.TestCase):
    """v3 Task 4: order, bullet caps, only_if_strong, bottom-most trim."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.facts = Path(self.tmp.name) / "facts.yaml"
        self.facts.write_text(FACTS, encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def roles(self, p, i=0):
        return [e.role for e in p.sections[i].entries]

    def test_order_best_first(self):
        s = {"heading": "RESEARCH", "order": "best_first", "entries": [
            {"role": "ngo-role", "bullets": ["ngo-1"]}, {"role": "shop-role", "bullets": ["shop-1"]},
            {"role": "lab-role", "bullets": ["lab-1"]}]}
        p = tailor.select(plan([s]), "3D mesh segmentation models for rendering", self.facts)
        self.assertEqual(self.roles(p), ["lab-role", "ngo-role", "shop-role"])

    def test_best_first_needs_clear_margin(self):
        e = lambda r: tailor.Entry(role=r, bullets=[r.replace("role", "1")])
        es = [e("lab-role"), e("ngo-role"), e("shop-role")]
        near = {"entry:lab-role": 3.4, "entry:ngo-role": 4.2, "entry:shop-role": 1.0}
        self.assertEqual([x.role for x in tailor._order(es, "best_first", near)][0], "lab-role")
        clear = {"entry:lab-role": 2.0, "entry:ngo-role": 4.2, "entry:shop-role": 1.0}
        self.assertEqual([x.role for x in tailor._order(es, "best_first", clear)][0], "ngo-role")

    def test_order_match_groups_adjacent(self):
        s = {"heading": "PROJECTS", "order": "match", "entries": [
            {"role": "nn-role", "bullets": ["nn-1"], "group": "dl"},
            {"role": "cake-role", "bullets": ["cake-1"]},
            {"role": "ray-role", "bullets": ["ray-1"]},
            {"role": "gl-role", "bullets": ["gl-1"], "group": "dl"}]}
        job = "Rendering: ray tracing with shadows and reflections, shaders, shadow mapping."
        p = tailor.select(plan([s]), job, self.facts)
        r = self.roles(p)
        self.assertEqual(r[0], "ray-role")
        self.assertEqual(abs(r.index("nn-role") - r.index("gl-role")), 1)   # group stays together
        self.assertEqual(r[-1], "cake-role")

    def test_more_bullets_first(self):
        # best match has 1 bullet: it may not cap the 3-bullet roles; fewer-bullet entries go below
        s = {"heading": "RESEARCH", "order": "best_first", "entries": [
            {"role": "lab-role", "bullets": ["lab-2", "lab-3", "lab-1"]},
            {"role": "ray-role", "bullets": ["ray-1", "ray-2", "ray-3"]},
            {"role": "ngo-role", "bullets": ["ngo-1"]}]}
        p = tailor.select(plan([s]), "donor reports for an NGO", self.facts)
        self.assertEqual([len(e.bullets) for e in p.sections[0].entries], [3, 3, 1])
        self.assertEqual(self.roles(p)[-1], "ngo-role")

    def test_counts_beat_group_adjacency(self):
        # Ruling: "never a 3-bullet entry below a 2-bullet one" wins over keeping a group together
        s = {"heading": "PROJECTS", "order": "match", "entries": [
            {"role": "ray-role", "bullets": ["ray-1", "ray-2", "ray-3"], "group": "g"},
            {"role": "nn-role", "bullets": ["nn-1"], "group": "g"},
            {"role": "cake-role", "bullets": ["cake-1", "cake-2"]}]}
        p = tailor.select(plan([s]), "ray tracing reflections shadows neural networks bakery", self.facts)
        self.assertEqual([len(e.bullets) for e in p.sections[0].entries], [3, 2, 1])

    def test_cap_three(self):
        s = {"heading": "RESEARCH", "entries": [{"role": "lab-role", "bullets": ["lab-1", "lab-2", "lab-3"]},
                                                 {"role": "ray-role", "bullets": ["ray-1", "ray-2", "ray-3"]}]}
        p = plan([s])
        p.sections[0].entries[0].bullets.append("cake-1")        # 4 bullets in one entry
        p = tailor.select(p, "anything", self.facts)
        self.assertEqual(len(p.sections[0].entries[0].bullets), 3)

    def test_counts_decrease(self):
        s = {"heading": "RESEARCH", "entries": [
            {"role": "ngo-role", "bullets": ["ngo-1"]},
            {"role": "lab-role", "bullets": ["lab-1", "lab-2", "lab-3"]},
            {"role": "film-role"},                                  # no bullets: ignored by the rule
            {"role": "ray-role", "bullets": ["ray-1", "ray-2"]}]}
        p = tailor.select(plan([s]), "mesh segmentation ray tracing", self.facts)
        self.assertEqual([len(e.bullets) for e in p.sections[0].entries], [3, 2, 1, 0])   # more bullets first

    def strong_plan(self):
        return plan([
            {"heading": "RESEARCH", "entries": [{"role": "lab-role", "bullets": ["lab-1"]},
                                                 {"role": "ngo-role", "bullets": ["ngo-1"]}]},
            {"heading": "PROJECTS", "entries": [{"role": "ray-role", "bullets": ["ray-1"]}]},
            {"heading": "WRITING", "only_if_strong": True, "entries": [
                {"role": "film-role", "bullets": ["film-1"]}, {"role": "paper-role", "bullets": ["paper-1"]}]}])

    def test_only_if_strong_kept(self):
        job = "Rendering and graphics research writer: ray tracing, mesh segmentation, campus features."
        p = tailor.select(self.strong_plan(), job, self.facts)
        self.assertEqual([s.heading for s in p.sections][-1], "WRITING")
        self.assertEqual(self.roles(p, 2), ["paper-role"])          # only the best one

    def test_only_if_strong_dropped(self):
        job = "Ray tracing with shadows and reflections; mesh segmentation models; donor reports."
        p = tailor.select(self.strong_plan(), job, self.facts)
        self.assertNotIn("WRITING", [s.heading for s in p.sections])

    def test_only_if_strong_needs_top_quarter(self):
        # above the median but below the top quarter of the other entries: left out
        p = plan([{"heading": "RESEARCH", "entries": [{"role": r, "bullets": [b]} for r, b in
                   [("lab-role", "lab-1"), ("ngo-role", "ngo-1"), ("shop-role", "shop-1"), ("ray-role", "ray-1")]]},
                  {"heading": "WRITING", "only_if_strong": True, "entries": [{"role": "paper-role", "bullets": ["paper-1"]}]}])
        sc = {"entry:lab-role": 5.0, "entry:ngo-role": 4.0, "entry:shop-role": 1.0, "entry:ray-role": 0.5,
              "entry:paper-role": 3.0}
        p.scores.update(sc)
        tailor._only_if_strong(p)
        self.assertEqual(p.sections[1].entries, [])

    def test_strong_entry_dropped_first(self):
        job = "Rendering and graphics research writer: ray tracing, mesh segmentation, campus features."
        p = tailor.select(self.strong_plan(), job, self.facts)
        for e in p.sections[0].entries + p.sections[1].entries:
            e.optional = True
        self.assertEqual(tailor._drop_one(p), "paper-role (whole entry)")

    # ---- one non-CS role inside the experience section (owner, 2026-12-27: only two sections)
    def strong_entry_plan(self):
        return plan([
            {"heading": "RESEARCH", "entries": [
                {"role": "lab-role", "bullets": ["lab-1"]}, {"role": "ngo-role", "bullets": ["ngo-1"]},
                {"role": "film-role", "bullets": ["film-1"], "only_if_strong": True},
                {"role": "paper-role", "bullets": ["paper-1"], "only_if_strong": True}]},
            {"heading": "PROJECTS", "entries": [{"role": "ray-role", "bullets": ["ray-1"]}]}])

    def test_strong_entry_kept_inside_section(self):
        job = "Rendering and graphics research writer: ray tracing, mesh segmentation, campus features."
        p = tailor.select(self.strong_entry_plan(), job, self.facts)
        roles = self.roles(p, 0)
        self.assertIn("paper-role", roles)                    # the best one, in the same section
        self.assertNotIn("film-role", roles)
        self.assertEqual([s.heading for s in p.sections], ["RESEARCH", "PROJECTS"])

    def test_strong_entry_dropped_inside_section(self):
        job = "Ray tracing with shadows and reflections; mesh segmentation models; donor reports."
        p = tailor.select(self.strong_entry_plan(), job, self.facts)
        self.assertEqual(set(self.roles(p, 0)), {"lab-role", "ngo-role"})

    def test_strong_entry_dropped_first_by_fit(self):
        job = "Rendering and graphics research writer: ray tracing, mesh segmentation, campus features."
        p = tailor.select(self.strong_entry_plan(), job, self.facts)
        for s in p.sections:
            for e in s.entries:
                e.optional = True
        self.assertEqual(tailor._drop_one(p), "paper-role (whole entry)")

    def test_trim_keeps_counts_non_increasing(self):
        p = plan([{"heading": "PROJECTS", "trim_first": True, "order": "match", "entries": [
            {"role": "ray-role", "bullets": ["ray-1", "ray-2", "ray-3"]},
            {"role": "cake-role", "bullets": ["cake-1", "cake-2", "cake-3"]},
            {"role": "nn-role", "bullets": ["nn-1"]}]}])
        p = tailor.select(p, "ray tracing rendering meshes bakery website", self.facts)
        while True:
            counts = [len(e.bullets) for e in p.sections[0].entries]
            self.assertEqual(counts, sorted(counts, reverse=True))
            if tailor._drop_one(p) is None or all(c == 1 for c in counts):
                break


# ---------------------------------------------------------------- Task 2: layout choice
from unittest import mock  # noqa: E402

from jobsearch import cli  # noqa: E402
from jobsearch.agents import reviewer  # noqa: E402
from jobsearch.config import settings  # noqa: E402

SCOUT = settings["scout"]


class LayoutChoice(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.default = self.dir / "cv_base.yaml"
        self.cs = self.dir / "cv_base_cs.yaml"
        self.default.write_text("x"), self.cs.write_text("x")
        self.cfg = {"base": str(self.default), "base_cs": str(self.cs)}

    def tearDown(self):
        if hasattr(self, "conn"):
            self.conn.close()            # Windows cannot delete an open file
        for c in cli._OPENED:
            c.close()
        cli._OPENED.clear()
        self.tmp.cleanup()

    def test_is_cs_job(self):
        self.assertTrue(tailor.is_cs_job("Marketing role", SCOUT, kind="generic"))
        self.assertTrue(tailor.is_cs_job("Marketing role", SCOUT, track="cv_robotics_research"))
        self.assertTrue(tailor.is_cs_job("Software engineer for data and machine learning", SCOUT))
        self.assertFalse(tailor.is_cs_job("Engineer wanted for our data team", SCOUT))      # 2 words
        self.assertFalse(tailor.is_cs_job("Caseworker supporting refugee families", SCOUT, kind="target",
                                          track="ai_for_good"))

    def test_choose_base_cs_and_override(self):
        job = "Software engineer for data and machine learning"
        self.assertEqual(tailor.choose_base(job, self.cfg, SCOUT), (self.cs, "cs", None))
        self.assertEqual(tailor.choose_base(job, self.cfg, SCOUT, layout="default"), (self.default, "default", None))
        self.assertEqual(tailor.choose_base("Caseworker", self.cfg, SCOUT, layout="cs"), (self.cs, "cs", None))
        self.assertEqual(tailor.choose_base("Caseworker", self.cfg, SCOUT), (self.default, "default", None))

    def test_cs_base_missing_falls_back(self):
        self.cs.unlink()
        path, layout, note = tailor.choose_base("Software engineer, data, machine learning", self.cfg, SCOUT)
        self.assertEqual((path, layout), (self.default, "default"))
        self.assertIn("cv_base_cs.yaml", note)

    def test_fit_records_base(self):
        facts = self.dir / "facts.yaml"
        facts.write_text(FACTS, encoding="utf-8")
        p = tailor.select(plan([{"heading": "RESEARCH", "entries": [
            {"role": "lab-role", "bullets": ["lab-1"]}]}]), "mesh", facts)
        real, tailor.render = tailor.render, lambda p, out, *a, **k: {"job": p.job, "cv": "x", "facts": p.fact_ids()}
        try:
            out = self.dir / "cv.docx"
            r = tailor.fit(p, out, facts, counter=lambda paths: [1] * len(paths), base_path=self.cs, layout="cs")
        finally:
            tailor.render = real
        rec = json.loads(out.with_suffix(".facts.json").read_text())
        self.assertEqual((rec["base_path"], rec["layout"]), (str(self.cs), "cs"))
        self.assertEqual(r["layout"], "cs")

    def test_reviewer_uses_record_base(self):
        rel = {"base_path": "data/cv_base_cs.yaml"}
        self.assertEqual(reviewer.record_base(rel, None), Path(reviewer.ROOT) / "data/cv_base_cs.yaml")
        self.assertEqual(reviewer.record_base(rel, self.default), self.default)        # explicit wins
        self.assertIsNone(reviewer.record_base({}, None))
        self.assertIsNone(reviewer.record_base(None, None))

    def run_cli(self, *args):
        seen = {}

        def fake_fit(plan, out, **kw):
            seen.update(kw, out=out)
            Path(out).parent.mkdir(parents=True, exist_ok=True)
            Path(out).write_bytes(b"docx")
            return {"pages": 1, "dropped": [], "final_plan": plan, "facts": []}
        job = self.dir / "job.txt"
        job.write_text("Software engineer for data and machine learning")
        cfg = dict(settings["tailor"], base=str(self.default), base_cs=str(self.cs), out_dir=str(self.dir / "cvs"))
        with mock.patch.dict(settings, {"tailor": cfg}), \
                mock.patch.object(tailor, "load_plan", return_value=mock.sentinel.base), \
                mock.patch.object(tailor, "select", side_effect=lambda b, t: tailor.Plan.model_validate(
                    {"sections": [{"heading": "X", "entries": [{"line": "profile-name"}]}]})), \
                mock.patch.object(tailor, "fit", side_effect=fake_fit), \
                mock.patch.object(tailor, "save_plan"), \
                mock.patch.object(cli, "_save_posting", return_value="data/postings/x.txt"), \
                mock.patch.object(cli, "_auto_review"), \
                mock.patch("jobsearch.agents.pagecheck.export_pdf",
                           side_effect=lambda d, pdf: seen.update(pdf=(d, pdf)) or pdf):
            code = cli.main(["tailor", "make", "t", "--job", str(job), *args])
        return code, seen

    def test_cli_make_writes_pdf(self):
        # owner, 2026-12-27: every CV gets a PDF that looks like the Word view
        code, seen = self.run_cli()
        out = Path(seen["out"])
        self.assertEqual((code, seen.get("pdf")), (0, (out, out.with_suffix(".pdf"))))

    def test_tailor_job_from_opp_text(self):
        from jobsearch import db
        dbf = self.dir / "app.db"
        conn = self.conn = db.connect(dbf)
        db.migrate(conn)
        conn.execute("INSERT INTO opportunities (title, kind, track, posting_text, status) "
                     "VALUES ('Graphics Intern', 'target', 'cv_robotics_research', 'Rendering with OpenGL.', 'new')")
        conn.commit()
        oid = conn.execute("SELECT id FROM opportunities").fetchone()[0]
        import argparse
        a = argparse.Namespace(db=str(dbf), opp=oid, job=None)
        scout = dict(settings["scout"], postings_dir=str(self.dir / "postings"))
        with mock.patch.dict(settings, {"scout": scout}):
            f, kind, track = cli._tailor_job(a)
        self.assertEqual(Path(f).read_text(), "Rendering with OpenGL.")
        self.assertEqual((kind, track), ("target", "cv_robotics_research"))

    def test_cli_refuses_phd(self):
        job = self.dir / "phd.txt"
        job.write_text("Postdoctoral researcher in computer vision")
        with mock.patch.object(tailor, "fit") as fit:
            self.assertEqual(cli.main(["tailor", "make", "t", "--job", str(job)]), 1)
        fit.assert_not_called()

    def test_cli_make_layouts(self):
        code, seen = self.run_cli()
        self.assertEqual((code, seen["layout"], seen["base_path"]), (0, "cs", self.cs))
        code, seen = self.run_cli("--layout", "default")
        self.assertEqual((seen["layout"], seen["base_path"]), ("default", self.default))

    def test_cli_render_keeps_base(self):
        planf = self.dir / "t.plan.yaml"
        planf.write_text("x")
        planf.with_suffix(".facts.json").write_text(json.dumps(
            {"posting": "data/postings/x.txt", "base_path": str(self.cs), "layout": "cs"}))
        seen = {}
        with mock.patch.object(tailor, "load_plan", return_value=tailor.Plan.model_validate(
                    {"sections": [{"heading": "X", "entries": [{"line": "profile-name"}]}]})), \
                mock.patch.object(tailor, "fit", side_effect=lambda plan, out, **kw: seen.update(kw) or
                                  {"pages": 1, "dropped": [], "final_plan": plan, "facts": []}):
            self.assertEqual(cli.main(["tailor", "render", str(planf)]), 0)
        self.assertEqual((seen["base_path"], seen["layout"]), (str(self.cs), "cs"))

    def test_cli_opp_generic_gets_cs(self):
        from jobsearch import db
        dbf = self.dir / "app.db"
        conn = self.conn = db.connect(dbf)
        db.migrate(conn)
        conn.execute("INSERT INTO opportunities (title, kind, track, posting_text, status) "
                     "VALUES ('Software Engineer Intern', 'generic', 'other', 'Join our team.', 'new')")
        conn.commit()
        oid = conn.execute("SELECT id FROM opportunities").fetchone()[0]
        job = self.dir / "job.txt"
        job.write_text("Join our team.")                       # no tech words: only kind=generic decides
        seen = {}
        cfg = dict(settings["tailor"], base=str(self.default), base_cs=str(self.cs), out_dir=str(self.dir / "cvs"))
        with mock.patch.dict(settings, {"tailor": cfg}), \
                mock.patch.object(tailor, "load_plan", return_value=mock.sentinel.base), \
                mock.patch.object(tailor, "select", side_effect=lambda b, t: tailor.Plan.model_validate(
                    {"sections": [{"heading": "X", "entries": [{"line": "profile-name"}]}]})), \
                mock.patch.object(tailor, "fit", side_effect=lambda plan, out, **kw: seen.update(kw) or
                                  {"pages": 1, "dropped": [], "final_plan": plan, "facts": []}), \
                mock.patch.object(tailor, "save_plan"), mock.patch.object(cli, "_auto_review"), \
                mock.patch.object(cli, "_save_posting", return_value="data/postings/x.txt"):
            code = cli.main(["--db", str(dbf), "tailor", "make", "t", "--opp", str(oid), "--job", str(job)])
        self.assertEqual((code, seen["layout"]), (0, "cs"))


if __name__ == "__main__":
    unittest.main()
