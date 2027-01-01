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
    "tailor": {"template": "resources/Brown Fillable Resume Template -- MAKE A COPY!(1).docx", "base": "data/cv_base.yaml", "out_dir": "data/cvs",
               "soffice": "", "headings": []},
    "outreach": {"profile": "data/outreach.yaml", "templates": "prompts/outreach", "out_dir": "data/drafts",
                 "season": "Summer 2027", "call_minutes": "15-20", "max_words": {}, "banned": [],
                 "flowery": []},
    "cover": {"template": "templates/cover_letter.docx", "glue": "prompts/cover/letter.txt",
              "out_dir": "data/covers", "bullets_per_role": 2, "max_words": 400},
    "scout": {"profile": "data/scout.yaml", "watch": "data/watch.yaml", "postings_dir": "data/postings",
              "llm_top_n": 20, "tracks": {}, "signals": {}, "screen": {}, "geo": {}, "list_sources": [],
              "h1b_urls": []},
    "people": {"config": "data/people.yaml", "role_tiers": [], "role_default": 0.2, "not_now_days": 30,
               "open_pick_days": 7, "people_per_day": 5},
    "reviewer": {"max_rounds": 3},
    "llm": {"base_url": "http://localhost:11434/v1", "model": "qwen2.5:14b", "strong_model": "",
            "api_key_env": "JOBSEARCH_LLM_KEY"},
}


def load_settings(root: Path = ROOT) -> dict:
    cfg = {k: dict(v) for k, v in _DEFAULTS.items()}
    for name in ("settings.toml", "settings.local.toml"):      # .local: this computer only (gitignored), e.g. its model
        f = root / "config" / name
        if f.exists():
            user = tomllib.loads(f.read_text(encoding="utf-8"))
            for section, values in user.items():
                cfg.setdefault(section, {}).update(values)
    return cfg


settings = load_settings()


def db_path() -> Path:
    return ROOT / settings["paths"]["db"]


def facts_path() -> Path:
    return ROOT / settings["paths"]["facts"]
