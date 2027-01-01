"""Loads the Scout profile: your personal goals (visa status, location tiers, weights, priorities).

It lives in data/scout.yaml, which is gitignored, so your goals never reach the public repo.
config/scout.example.yaml shows the format and is used (with a warning) if yours is missing.
"""
from __future__ import annotations

from pathlib import Path

import yaml

from ..config import ROOT, settings

EXAMPLE = ROOT / "config" / "scout.example.yaml"
SIGNALS = ("research", "ngo", "track", "location", "converts", "h1b", "big_tech")


def _read(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def load_profile(path: Path | None = None) -> dict:
    path = Path(path) if path else ROOT / settings.get("scout", {}).get("profile", "data/scout.yaml")
    if not path.exists():
        print(f"Scout profile {path} not found; using the example profile (config/scout.example.yaml).")
        path = EXAMPLE
    p = _read(path)
    p.setdefault("us_status", "none")
    p["work_authorized"] = [str(x).lower() for x in (p.get("work_authorized") or [])]
    tiers = p.get("location_tiers") or {}
    p["location_tiers"] = {k: [[str(x).lower() for x in t] for t in tiers.get(k, [])] for k in ("summer", "long")}
    w = p.get("weights") or {}
    # Every signal present, as a float (a missing one weighs 0).
    p["weights"] = {k: {s: float((w.get(k) or {}).get(s, 0.0)) for s in SIGNALS} for k in ("summer", "long")}
    # Long-term US jobs that say they won't sponsor: score multiplied by this (F-1 only).
    p["long_no_sponsor_factor"] = float(p.get("long_no_sponsor_factor", 0.5))
    # Long-list roles with no technical word at all: score multiplied by this.
    p["long_no_tech_factor"] = float(p.get("long_no_tech_factor", 0.6))
    order = p.get("track_order") or ["ai_for_good", "cv_robotics_research", "investigative", "other"]
    # Groups of equal tracks; a plain name is a group of one.
    p["track_order"] = [[g] if isinstance(g, str) else list(g) for g in order]
    p["big_tech"] = [str(x).lower() for x in (p.get("big_tech") or [])]
    pr = p.get("priorities") or {}
    p["priorities"] = {k: str(pr.get(k, "")) for k in ("summer", "long")}
    return p
