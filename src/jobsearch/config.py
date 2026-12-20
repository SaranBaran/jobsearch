"""Loads config/settings.toml (non-secret). Override the project root with JOBSEARCH_HOME."""
import os
import tomllib
from pathlib import Path

ROOT = Path(os.environ.get("JOBSEARCH_HOME") or Path(__file__).resolve().parents[2])

_DEFAULTS = {
    "paths": {"db": "data/app.db", "facts": "data/facts.yaml"},
    "pacing": {"org_cooldown_days": 14, "followup_days": 10},
    "digest": {"deadline_window_days": 14},
    "xlsx": {
        "people_sheets": ["Networking Tracker", "Application Tracker"],
        "warm_sheets": ["Warm Leads"],
        "org_sheets": ["Organizations"],
    },
    "tailor": {"template": "CV/template.docx", "base": "data/cv_base.yaml", "out_dir": "data/cvs",
               "soffice": "", "headings": []},
}


def load_settings(root: Path = ROOT) -> dict:
    cfg = {k: dict(v) for k, v in _DEFAULTS.items()}
    f = root / "config" / "settings.toml"
    if f.exists():
        user = tomllib.loads(f.read_text())
        for section, values in user.items():
            cfg.setdefault(section, {}).update(values)
    return cfg


settings = load_settings()


def db_path() -> Path:
    return ROOT / settings["paths"]["db"]


def facts_path() -> Path:
    return ROOT / settings["paths"]["facts"]
