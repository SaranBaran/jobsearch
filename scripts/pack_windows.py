"""Pack what is not on GitHub (your data and source documents) for a move to a Windows computer.

    python scripts/pack_windows.py            # writes ~/Desktop/jobsearch-windows.zip

On Windows: unzip it and double-click setup.cmd, and follow "START HERE.txt".
The zip holds personal data, so it never goes in the repo. No password is in it (setup asks for the two keys).
"""
from __future__ import annotations

import argparse
import json
import re
import runpy
import shutil
import sqlite3
import subprocess
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FOLDERS = ("data", "CV", "external", "docs/superpowers")     # gitignored folders
SKIP = re.compile(r"\.bak-|\.DS_Store$|^data/bench/|\.db-(wal|shm|journal)$")      # old backups stay on the old computer

START = """1. Double-click setup.cmd
2. Press Yes when Windows asks to allow an install.
3. Paste the two keys when a window asks for them.
4. In Chrome: Developer mode on, "Load unpacked", paste the folder (it is already copied), Select Folder.

Keep this zip private: it holds your CVs, answers and tracker.
"""

def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, encoding="utf-8").stdout.strip()


def copy_private(root: Path, out: Path) -> None:
    for name in FOLDERS:
        for f in (root / name).rglob("*"):
            rel = f.relative_to(root).as_posix()
            if f.is_file() and not SKIP.search(rel) and rel != "data/app.db":
                (out / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(f, out / rel)
    if (root / "data/app.db").exists():                 # a clean copy, also while the app is running
        (out / "data").mkdir(parents=True, exist_ok=True)
        src = sqlite3.connect(f"file:{(root / 'data/app.db').as_posix()}?mode=ro", uri=True)
        dst = sqlite3.connect(out / "data/app.db")
        src.backup(dst)
        src.close(), dst.close()


def pack(root: Path, home: Path, out_zip: Path, branch: str | None = None) -> Path:
    with tempfile.TemporaryDirectory() as tmp:
        top = Path(tmp) / "jobsearch-windows"
        (top / "private").mkdir(parents=True)
        copy_private(root, top / "private")
        (top / "package.json").write_text(json.dumps({
            "repo": git(root, "remote", "get-url", "origin"), "branch": branch or git(root, "branch", "--show-current"),
            "old_root": str(root), "git_name": git(root, "config", "user.name"), "git_email": git(root, "config", "user.email")}, indent=2), encoding="utf-8")
        (top / "START HERE.txt").write_text(START, encoding="utf-8")
        shutil.copyfile(root / "scripts/setup_windows.ps1", top / "setup.ps1")
        (top / "setup.cmd").write_bytes(b'@powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup.ps1"\r\n@pause\r\n')
        extra = root / "data/move/pack_extra.py"            # your own additions, if any (gitignored)
        if extra.exists():
            runpy.run_path(str(extra))["add"](root, home, top)
        with zipfile.ZipFile(out_zip, "w", zipfile.ZIP_DEFLATED) as z:
            for f in sorted(top.rglob("*")):
                if f.is_file():
                    z.write(f, f.relative_to(tmp).as_posix())
    return out_zip


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", type=Path, default=ROOT)
    ap.add_argument("--home", type=Path, default=Path.home())
    ap.add_argument("--out", type=Path, default=Path.home() / "Desktop/jobsearch-windows.zip")
    ap.add_argument("--branch")
    a = ap.parse_args()
    if git(a.root, "status", "--porcelain") or git(a.root, "log", "--oneline", "@{u}.."):
        print("Note: some code is not pushed yet, and the other computer gets its code from GitHub.")
    p = pack(a.root.resolve(), a.home, a.out, a.branch)
    print(f"{p}  {p.stat().st_size / 1e6:.0f} MB")
