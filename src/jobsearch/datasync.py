"""Keeps the owner's private data the same on two computers, through a PRIVATE GitHub repo of their own.

One computer at a time is "in use": only that one changes and uploads the data. Opening the app on the other one shows a
button that brings the latest data over and makes that computer the one in use (two changed databases cannot be merged).
Nothing is lost when both changed the same file: the version that gives way is kept in data/sync-backup/.

Synced: data/ (without backups), CV/, external/, docs/superpowers/, and what data/sync_extra.json lists. Passwords never are:
they live in each computer's own password store (keys.py). File paths are stored as /JOBSEARCH/... and turned into this computer's.

    python -m jobsearch.datasync start <private repo url>     once, on the computer that has the data
    python -m jobsearch.datasync join <private repo url>      on the other one (no data of its own is overwritten without a copy)
    python -m jobsearch.datasync status | here                see who is in use / use this computer
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

from .config import ROOT

FOLDERS = ("data", "CV", "external", "docs/superpowers")
SKIP = re.compile(r"\.bak-|(^|/)(\.DS_Store|\.gitkeep)$|^data/(bench|sync-backup)/|\.db-(wal|shm|journal)$|\.log$|\.part$")
DB = "data/app.db"
HOME_MARK = "/JOBSEARCH"                # stands for the project folder in synced files
ACTIVE = "active.json"                  # in the repo: which computer is in use
EVERY = 120                             # seconds between uploads


class SyncError(Exception):
    """Said to the owner as it is: no internet, not signed in to GitHub..."""


# ---------- file paths: this computer's <-> portable ----------

def _walk(value, change):
    if isinstance(value, str):
        return change(value)
    if isinstance(value, list):
        return [_walk(v, change) for v in value]
    if isinstance(value, dict):
        return {k: _walk(v, change) for k, v in value.items()}
    return value


def to_portable(root: Path):
    here = str(root)
    return here, lambda s: HOME_MARK + s[len(here):].replace("\\", "/") if s.startswith((here + "/", here + "\\")) else s


def to_here(root: Path):
    return HOME_MARK, lambda s: str(root.joinpath(*s[len(HOME_MARK) + 1:].split("/"))) if s.startswith(HOME_MARK + "/") else s


def _text(text: str, change) -> str:
    """One path, or JSON with paths in it. Other text that only mentions a folder stays as it is."""
    new = change(text)
    if new != text:
        return new
    try:
        old = json.loads(text)
    except ValueError:
        return text
    new = _walk(old, change)
    return text if new == old else json.dumps(new, ensure_ascii=False)


def convert_file(src: Path, dst: Path, mark: str, change) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.suffix == ".json":
        text = src.read_text(encoding="utf-8")
        if mark in text or mark.replace("\\", "\\\\") in text:
            dst.write_bytes(json.dumps(_walk(json.loads(text), change), indent=2, ensure_ascii=False).encode("utf-8"))
            return
    shutil.copyfile(src, dst)


def convert_db(path: Path, mark: str, change) -> None:
    conn = sqlite3.connect(path)
    try:
        for (table,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'").fetchall():
            for col in [r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')]:
                for rowid, text in conn.execute(f'SELECT rowid, "{col}" FROM "{table}" WHERE typeof("{col}") = \'text\' AND '
                                                f'(instr("{col}", ?) OR instr("{col}", ?))', (mark, mark.replace("\\", "\\\\"))).fetchall():
                    new = _text(text, change)
                    if new != text:
                        conn.execute(f'UPDATE "{table}" SET "{col}" = ? WHERE rowid = ?', (new, rowid))
        conn.commit()
    finally:
        conn.close()


def copy_db(src: Path, dst: Path) -> None:
    """A complete copy, also while the app is using either file."""
    a = sqlite3.connect(f"{src.resolve().as_uri()}?mode=ro", uri=True)
    b = sqlite3.connect(dst, timeout=30)
    try:
        a.backup(b)
    finally:
        a.close()
        b.close()


def db_digest(path: Path) -> str:
    """The same for two databases with the same content, however the file itself is laid out."""
    conn, h = sqlite3.connect(path), hashlib.sha256()
    try:
        for line in conn.iterdump():
            h.update(line.encode("utf-8", "surrogatepass"))
    finally:
        conn.close()
    return h.hexdigest()


# ---------- the sync ----------

class Sync:
    def __init__(self, root: Path = ROOT, home: Path | None = None, name: str | None = None):
        self.root, self.home = Path(root).resolve(), Path(home or Path.home())
        self.dir = self.root / ".datasync"                  # gitignored in the public repo
        self.repo, self.state_file = self.dir / "repo", self.dir / "local.json"
        self.lock = threading.RLock()
        self.state = json.loads(self.state_file.read_text(encoding="utf-8")) if self.state_file.exists() else {
            "id": uuid.uuid4().hex, "name": name or ("Windows computer" if sys.platform == "win32" else "Mac"), "base": None, "db": None}
        self.active: dict = {}
        self.error, self.checked, self._seen = None, 0.0, None

    def ready(self) -> bool:
        return (self.repo / ".git").exists() and self.state_file.exists()

    def _save(self) -> None:
        self.dir.mkdir(exist_ok=True)
        part = self.state_file.with_suffix(".part")
        part.write_text(json.dumps(self.state, indent=2), encoding="utf-8")
        part.replace(self.state_file)

    def _git(self, *args: str, ask: bool = False, ok: bool = False, cwd: Path | None = None) -> str:
        env = dict(os.environ)
        if not ask:                     # in the background nobody can answer a sign-in window
            env.update(GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never")
        flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" and not ask else {}
        try:
            r = subprocess.run(["git", "-c", "core.autocrlf=false", "-c", "core.longpaths=true", *args], cwd=cwd or self.repo, env=env,
                               capture_output=True, timeout=600, **flags)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise SyncError(f"git did not work ({type(e).__name__})") from None
        if r.returncode and not ok:
            raise SyncError(f"git {args[0]}: " + (r.stderr.decode("utf-8", "replace").strip().splitlines() or ["failed"])[-1][:200])
        return r.stdout.decode("utf-8", "replace")

    # -- which files --

    def _extra(self) -> list[dict]:
        """data/sync_extra.json: [{"name": folder or file in the repo, "path": where it is, with {root} {home} {project},
        "once": true = only put there when missing, never uploaded}]"""
        for f in (self.root / "data/sync_extra.json", self.repo / "data/sync_extra.json"):
            if f.exists():
                break
        else:
            return []
        fill = {"{root}": self.root.as_posix(), "{home}": self.home.as_posix(), "{project}": re.sub(r"[^A-Za-z0-9]", "-", str(self.root))}
        out = []
        for e in json.loads(f.read_text(encoding="utf-8")):
            for k, v in fill.items():
                e["path"] = e["path"].replace(k, v)
            out.append(e)
        return out

    def _here(self, rel: str) -> tuple[Path, bool] | None:
        """(where a repo file belongs on this computer, only when missing?)"""
        for e in self._extra():
            if rel == e["name"]:
                return Path(e["path"]), bool(e.get("once"))
            if rel.startswith(e["name"] + "/"):
                return Path(e["path"]) / rel[len(e["name"]) + 1:], bool(e.get("once"))
        return (self.root / rel, False) if rel.startswith(tuple(f + "/" for f in FOLDERS)) else None

    def _files(self) -> dict[str, Path]:
        out = {}
        for name, top in [(f, self.root / f) for f in FOLDERS] + [(e["name"], Path(e["path"])) for e in self._extra() if not e.get("once")]:
            if top.is_file():
                out[name] = top
            for f in top.rglob("*") if top.is_dir() else ():
                rel = f"{name}/{f.relative_to(top).as_posix()}"
                if f.is_file() and not SKIP.search(rel):
                    out[rel] = f
        return out

    # -- this computer -> the local copy of the repo --

    def _export(self) -> tuple[set[str], str | None]:
        """Write this computer's files over the copy of the repo. Returns (the names that differ from the last sync, the
        database's digest)."""
        mark, change = to_portable(self.root)
        files, digest = self._files(), None
        for rel, src in files.items():
            dst = self.repo / rel
            if rel == DB:
                with tempfile.TemporaryDirectory() as tmp:
                    snap = Path(tmp) / "app.db"
                    copy_db(src, snap)
                    convert_db(snap, mark, change)
                    digest = db_digest(snap)
                    if digest != self.state["db"] or not dst.exists():
                        dst.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copyfile(snap, dst)
            else:
                convert_file(src, dst, mark, change)
        for rel in self._tree("HEAD"):
            place = self._here(rel)
            if place and not place[1] and rel not in files:
                (self.repo / rel).unlink(missing_ok=True)
        out = self._git("status", "--porcelain", "-z", "--no-renames", "--untracked-files=all")
        return {x[3:] for x in out.split("\0") if x} - {ACTIVE}, digest

    def _tree(self, ref: str) -> set[str]:
        return {x for x in self._git("ls-tree", "-r", "-z", "--name-only", ref, ok=True).split("\0") if x}

    # -- the repo -> this computer --

    def _apply(self, names: set[str]) -> None:
        mark, change = to_here(self.root)
        # the list of extra places first: the others depend on it
        for rel in sorted(names, key=lambda n: (n != "data/sync_extra.json", n == DB, n)):
            place = self._here(rel)
            src = self.repo / rel
            if not place or place[1] and place[0].exists():
                continue
            to = place[0]
            if not src.exists():
                if not place[1]:
                    to.unlink(missing_ok=True)
            elif rel == DB:
                with tempfile.TemporaryDirectory() as tmp:
                    new = Path(tmp) / "app.db"
                    shutil.copyfile(src, new)
                    self.state["db"] = db_digest(new)
                    convert_db(new, mark, change)
                    to.parent.mkdir(parents=True, exist_ok=True)
                    copy_db(new, to)
            else:
                convert_file(src, to, mark, change)

    def _keep(self, names: set[str]) -> Path | None:
        """Copies of this computer's versions that are about to give way."""
        files = self._files()
        top = self.root / "data/sync-backup" / datetime.now().strftime("%Y-%m-%d-%H%M%S")
        for rel in names & set(files):
            (top / rel).parent.mkdir(parents=True, exist_ok=True)
            copy_db(files[rel], top / rel) if rel == DB else shutil.copyfile(files[rel], top / rel)
        return top if top.exists() else None

    # -- steps --

    def _fetch(self, ask: bool = False) -> None:
        self._git("fetch", "-q", "origin", ask=ask)
        text = self._git("show", f"origin/main:{ACTIVE}", ok=True)
        self.active = json.loads(text) if text.strip() else {}

    def mine(self) -> bool:
        return not self.active or self.active.get("id") == self.state["id"]

    def _commit_push(self, digest: str | None) -> None:
        self._git("add", "-A")
        if self._git("status", "--porcelain"):
            self._git("commit", "-q", "-m", f"From the {self.state['name']}")
        self._git("push", "-q", "origin", "HEAD:refs/heads/main")
        self.state.update(base=self._git("rev-parse", "HEAD").strip(), db=digest or self.state["db"])
        self._save()

    def _mark_active(self) -> None:
        self.active = {"id": self.state["id"], "name": self.state["name"], "saved": datetime.now().astimezone().isoformat(timespec="minutes")}
        (self.repo / ACTIVE).write_text(json.dumps(self.active, indent=2), encoding="utf-8")

    def _stamp(self) -> tuple:
        files = self._files()
        stats = [(n, s.st_mtime_ns, s.st_size) for n, f in sorted(files.items()) if (s := f.stat())]
        return tuple(stats)

    def tick(self) -> None:
        """Every two minutes, and before anything that changes data after a pause: who is in use? Upload what changed here."""
        with self.lock:
            self.checked = time.time()
            try:
                self._fetch()
                if not self.mine():
                    self.error = None
                    return
                stamp = self._stamp()
                if stamp != self._seen:
                    self._git("checkout", "-q", "-f", "-B", "main", "origin/main")
                    self._git("clean", "-q", "-fd")
                    changed, digest = self._export()
                    if changed:
                        self._mark_active()
                        self._commit_push(digest)
                    self._seen = stamp
                    self._tidy()
                self.error = None
            except (SyncError, OSError, sqlite3.Error, ValueError) as e:
                self.error = str(e) or type(e).__name__

    def _tidy(self) -> None:
        """Every upload holds the whole database until git packs it: a few MB instead of a few GB."""
        loose = re.search(r"^size: (\d+)", self._git("count-objects", "-v"), re.M)
        if loose and int(loose[1]) > 200_000:       # KB
            self._git("gc", "-q")

    def take_over(self, ask: bool = False) -> Path | None:
        """Bring the latest data here and make this the computer in use. Returns the folder with this computer's own versions
        of files that changed on both (normally None)."""
        with self.lock:
            kept = self._bring(ask)
            _, digest = self._export()
            self._mark_active()
            self._commit_push(digest)
            self._seen, self.error, self.checked = None, None, time.time()
            return kept

    def _bring(self, ask: bool) -> Path | None:
        self._fetch(ask)
        base = self.state["base"]
        if base:
            self._git("checkout", "-q", "-f", "--detach", base)
            self._git("clean", "-q", "-fd")
            here, _ = self._export()
            self._git("reset", "-q", "--hard")
            self._git("clean", "-q", "-fd")
            there = {x for x in self._git("diff", "--name-only", "--no-renames", "-z", base, "origin/main").split("\0") if x} - {ACTIVE}
            self._git("checkout", "-q", "-f", "-B", "main", "origin/main")
        else:                                       # the first time: everything comes from the repo
            self._git("checkout", "-q", "-f", "-B", "main", "origin/main")
            there, here = self._tree("HEAD") - {ACTIVE}, set(self._files())
        kept = self._keep(here & there)
        self._apply(there)
        self.state["base"] = self._git("rev-parse", "HEAD").strip()
        self._save()
        return kept

    # -- once --

    def _clone(self, url: str) -> None:
        if self.ready():
            raise SyncError("sync is already set up on this computer")
        self.dir.mkdir(exist_ok=True)
        shutil.rmtree(self.repo, ignore_errors=True)
        self._git("clone", "-q", url, str(self.repo), ask=True, cwd=self.dir)
        for k in ("user.name", "user.email"):       # the same (noreply) name as the code's commits
            if v := self._git("config", k, ok=True, cwd=self.root).strip():
                self._git("config", k, v)

    def start(self, url: str) -> None:
        self._clone(url)
        if self._tree("origin/main"):
            raise SyncError("that repo already has data: use join")
        self._git("checkout", "-q", "-B", "main")
        (self.repo / ".gitattributes").write_bytes(b"* -text\n")          # byte for byte on both computers
        _, digest = self._export()
        (self.repo / "git.json").write_text(json.dumps({k: self._git("config", k, ok=True).strip() for k in ("user.name", "user.email")}), encoding="utf-8")
        self._mark_active()
        self._commit_push(digest)

    def join(self, url: str) -> Path | None:
        if not self.ready():
            self._clone(url)
            f = self.repo / "git.json"
            for k, v in (json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}).items():
                for where in (self.repo, self.root):
                    if v:
                        self._git("config", k, v, cwd=where)
        kept = self._bring(ask=True) if not self.state["base"] else None
        self._save()
        return kept

    def run(self) -> None:
        """The background loop of the running app."""
        while True:
            time.sleep(EVERY)
            self.tick()


def update_code(root: Path = ROOT) -> bool:
    """Bring code pushed from the other computer. Only a plain fast-forward with no changes of its own here; else nothing."""
    def git(*a):
        return subprocess.run(["git", "-C", str(root), *a], capture_output=True, text=True, encoding="utf-8", timeout=60,
                              env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"})
    try:
        before = git("rev-parse", "HEAD").stdout
        if git("status", "--porcelain").stdout.strip() or git("fetch", "-q").returncode or git("merge", "-q", "--ff-only", "@{u}").returncode:
            return False
        if git("rev-parse", "HEAD").stdout == before:
            return False
        if git("diff", "--name-only", before.strip(), "HEAD", "--", "pyproject.toml", "scripts/constraints.txt").stdout.strip():
            subprocess.run([sys.executable, "-m", "pip", "install", "-q", "-e", str(root), "-c", str(root / "scripts/constraints.txt")], check=False, timeout=600)
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def main(argv: list[str]) -> int:
    s = Sync()
    try:
        if argv[:1] == ["start"] and len(argv) == 2:
            s.start(argv[1])
            print("Your data is in the private repo. This computer is the one in use.")
        elif argv[:1] == ["join"] and len(argv) == 2:
            kept = s.join(argv[1])
            print("Your data is on this computer." + (f" Your own versions of files that differed: {kept}" if kept else ""))
        elif argv == ["here"]:
            kept = s.take_over(ask=True)
            print("This computer is now the one in use." + (f" Files that changed on both, this computer's versions: {kept}" if kept else ""))
        elif argv == ["status"]:
            if not s.ready():
                print("Sync is not set up on this computer.")
                return 1
            s._fetch(ask=True)
            print(f"In use: {s.active.get('name')}, saved {s.active.get('saved')}" + (" (this computer)" if s.mine() else ""))
        else:
            print(__doc__)
            return 2
    except SyncError as e:
        print("Sync:", e)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
