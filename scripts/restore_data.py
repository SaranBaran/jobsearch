"""Put the packed private files in place and point the saved file paths at this computer (used by setup_windows.ps1).

    python scripts/restore_data.py <private folder> --old-root /old/path/jobsearch
"""
from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def moved(value, old: str, new: Path):
    """value with every path under the old project folder turned into this computer's path (also inside lists and dicts)."""
    if isinstance(value, str):
        return str(new.joinpath(*value[len(old):].strip("/").split("/"))) if value.startswith(old + "/") else value
    if isinstance(value, list):
        return [moved(v, old, new) for v in value]
    if isinstance(value, dict):
        return {k: moved(v, old, new) for k, v in value.items()}
    return value


def _moved_text(text: str, old: str, new: Path) -> str:
    if text.startswith(old + "/"):
        return moved(text, old, new)
    try:
        return json.dumps(moved(json.loads(text), old, new), ensure_ascii=False)
    except ValueError:
        return text                                     # ordinary text that mentions the folder


def fix_db(db: Path, old: str, new: Path) -> int:
    conn, n = sqlite3.connect(db), 0
    for (table,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'").fetchall():
        for col in [r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')]:
            rows = conn.execute(f'SELECT rowid, "{col}" FROM "{table}" WHERE typeof("{col}") = \'text\' AND instr("{col}", ?)',
                                (old + "/",)).fetchall()
            for rowid, text in rows:
                conn.execute(f'UPDATE "{table}" SET "{col}" = ? WHERE rowid = ?', (_moved_text(text, old, new), rowid))
            n += len(rows)
    conn.commit()
    conn.close()
    return n


def restore(private: Path, root: Path, old: str) -> str:
    if (root / "data/app.db").exists():
        return "Your data is already here: nothing copied."
    for f in private.rglob("*"):
        rel = f.relative_to(private)
        if not f.is_file() or rel.as_posix() == "data/app.db":
            continue
        to = root / rel
        to.parent.mkdir(parents=True, exist_ok=True)
        if f.suffix == ".json" and old + "/" in f.read_text(encoding="utf-8"):
            to.write_text(json.dumps(moved(json.loads(f.read_text(encoding="utf-8")), old, root), indent=2, ensure_ascii=False), encoding="utf-8")
        else:
            shutil.copyfile(f, to)
    # the database goes last: if this stops halfway, the next run starts over
    part = root / "data/app.db.part"
    part.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(private / "data/app.db", part)
    n = fix_db(part, old, root)
    part.replace(root / "data/app.db")
    return f"Your data is in place ({n} saved file paths updated)."


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("private", type=Path)
    ap.add_argument("--old-root", required=True)
    ap.add_argument("--root", type=Path, default=ROOT)
    a = ap.parse_args()
    print(restore(a.private.resolve(), a.root.resolve(), a.old_root.rstrip("/")))
