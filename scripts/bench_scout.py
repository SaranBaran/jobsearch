"""Scout benchmark: quality on graded cases + speed. Usage:
    python scripts/bench_scout.py data/bench/scout_cases.yaml [--profile data/scout.yaml] [--rows 2000]

Quality: for each case, checks the list it lands in, the screen result per list, and whether
higher-graded cases (A > B > C) score above lower ones (pairwise accuracy) per list.
Speed: ranks N synthetic postings in an in-memory DB.
Cases file format: see data/bench/ (personal, gitignored). Nothing here touches the network.
"""
import argparse
import itertools
import random
import sys
import tempfile
import time
from pathlib import Path

import yaml

from jobsearch import db
from jobsearch.agents import scout
from jobsearch.agents.scout_fetch import Posting
from jobsearch.agents.scout_profile import load_profile
from jobsearch.config import settings

GRADE = {"A": 3, "B": 2, "C": 1}


def quality(cases, profile, cfg):
    conn = db.connect(":memory:")
    db.migrate(conn)
    tmp = Path(tempfile.mkdtemp())
    ids = {}
    for c in cases:
        r = scout.save_posting(conn, Posting(org=c["org"], title=c["title"], location=c["location"], text=c["text"],
                                             url=f"https://bench.example/{c['id']}"), postings_dir=tmp, cfg=cfg)
        ids[r.id] = c
    h1b = {c["org"]: (c["h1b"], "FY-bench") for c in cases if c.get("h1b")}
    lookup = lambda name: h1b.get(name)
    list_ok = sum(1 for oid, c in ids.items()
                  if conn.execute("SELECT lists FROM opportunities WHERE id=?", (oid,)).fetchone()[0] == c["expect"]["lists"])
    report = {"cases": len(cases), "list_correct": list_ok, "screen": [0, 0], "pairs": {}, "misses": []}
    for oid, c in ids.items():
        got = conn.execute("SELECT lists FROM opportunities WHERE id=?", (oid,)).fetchone()[0]
        if got != c["expect"]["lists"]:
            report["misses"].append(f"list   {c['id']}: expected {c['expect']['lists']}, got {got}")
    for lst in ("summer", "long"):
        rows = {r.id: r for r in scout.rank(conn, lst, profile, cfg, include_skipped=True, h1b_lookup=lookup)}
        graded = []
        for oid, c in ids.items():
            exp = c["expect"].get(lst)
            if not exp or oid not in rows:
                continue
            grade, scr = exp
            r = rows[oid]
            report["screen"][1] += 1
            if r.screen == scr:
                report["screen"][0] += 1
            else:
                report["misses"].append(f"screen {lst:<6} {c['id']}: expected {scr}, got {r.screen} ({r.screen_why[:60]})")
            if r.screen != "skip":
                graded.append((GRADE[grade], r.final, c["id"], grade))
        good = total = 0
        for a, b in itertools.combinations(graded, 2):
            if a[0] == b[0]:
                continue
            hi, lo = (a, b) if a[0] > b[0] else (b, a)
            total += 1
            if hi[1] > lo[1]:
                good += 1
            else:
                report["misses"].append(f"order  {lst:<6} {hi[2]} ({hi[3]}, {hi[1]}) <= {lo[2]} ({lo[3]}, {lo[1]})")
        report["pairs"][lst] = (good, total, sorted(graded, key=lambda g: -g[1]))
    return report


def speed(n, profile, cfg):
    conn = db.connect(":memory:")
    db.migrate(conn)
    tmp = Path(tempfile.mkdtemp())
    rnd = random.Random(0)
    titles = ["Research Intern", "Software Engineer", "Robotics Intern", "Data Analyst", "ML Engineer, New Grad"]
    places = ["Berlin, Germany", "Boston, MA", "London, UK", "Toronto, ON", "Singapore", "Zurich"]
    words = "research lab robot perception vision NGO humanitarian full-time summer 2027 sponsor H-1B papers".split()
    t0 = time.perf_counter()
    for i in range(n):
        text = " ".join(rnd.choice(words) for _ in range(120))
        scout.save_posting(conn, Posting(org=f"Org {i % 300}", title=f"{rnd.choice(titles)} {i}",
                                         location=rnd.choice(places), text=text, url=f"https://s.example/{i}"),
                           postings_dir=tmp, cfg=cfg)
    t_save = time.perf_counter() - t0
    t0 = time.perf_counter()
    s = scout.rank(conn, "summer", profile, cfg, h1b_lookup=lambda n: None)
    l = scout.rank(conn, "long", profile, cfg, h1b_lookup=lambda n: None)
    t_rank = time.perf_counter() - t0
    return {"rows": n, "save_s": t_save, "rank_both_s": t_rank, "summer": len(s), "long": len(l)}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("cases")
    ap.add_argument("--profile")
    ap.add_argument("--rows", type=int, default=2000)
    a = ap.parse_args(argv)
    profile = load_profile(Path(a.profile) if a.profile else None)
    cfg = settings["scout"]
    cases = yaml.safe_load(Path(a.cases).read_text())
    q = quality(cases, profile, cfg)
    print(f"QUALITY ({q['cases']} graded cases)")
    print(f"  list choice correct: {q['list_correct']}/{q['cases']}")
    print(f"  screen correct:      {q['screen'][0]}/{q['screen'][1]}")
    for lst, (good, total, order) in q["pairs"].items():
        print(f"  {lst:<6} ranking: {good}/{total} graded pairs in the right order ({100 * good / max(total, 1):.0f}%)")
        print("    " + "  ".join(f"{g[2]}({g[3]} {g[1]})" for g in order))
    if q["misses"]:
        print("  misses:")
        for m in q["misses"]:
            print("   -", m)
    sp = speed(a.rows, profile, cfg)
    print(f"SPEED ({sp['rows']} synthetic postings)")
    print(f"  save: {sp['save_s']:.2f} s   rank both lists: {sp['rank_both_s']:.2f} s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
