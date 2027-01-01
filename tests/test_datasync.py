"""Two computers, one private repo (a plain folder here): who is in use, what moves, and that nothing is lost."""
import json
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path

from jobsearch.datasync import Sync, SyncError


def git(*a, cwd):
    subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True)


class TwoComputers(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)      # git keeps read-only files on Windows
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.url = str(self.tmp / "private.git")
        git("init", "-q", "--bare", "-b", "main", self.url, cwd=self.tmp)
        self.a, self.b = self.computer("a", "Mac"), self.computer("b", "Windows computer")
        self.write(self.a, "data/facts.yaml", "a: ğ\r\n")
        self.write(self.a, "data/app.db.bak-before-x", "old")
        self.write(self.a, "data/cvs/é.facts.json", json.dumps({"base": str(self.a.root / "data" / "cv.yaml"), "l": [1]}))
        self.write(self.a, "data/sync_extra.json", json.dumps([{"name": "notes", "path": "{home}/n/{project}"}, {"name": "data/seed", "path": "{root}/conf", "once": True}]))
        self.write(self.a, "data/seed/x.json", "{}")
        self.notes(self.a).mkdir(parents=True)
        (self.notes(self.a) / "m.md").write_text("note", encoding="utf-8")
        self.sql(self.a, "CREATE TABLE reviews (path TEXT, report TEXT, note TEXT)")
        here = str(self.a.root / "data" / "covers" / "é.docx")
        self.sql(self.a, "INSERT INTO reviews VALUES (?, ?, ?)", here, json.dumps({"path": here}), f"see {here} there")
        self.a.start(self.url)

    def computer(self, folder, name):
        root = self.tmp / folder / "jobsearch"
        root.mkdir(parents=True)
        git("init", "-q", cwd=root)
        git("config", "user.name", "Alex", cwd=root), git("config", "user.email", "alex@example.org", cwd=root)
        return Sync(root, self.tmp / folder / "home", name)

    def notes(self, c):
        import re
        return c.home / "n" / re.sub(r"[^A-Za-z0-9]", "-", str(c.root))

    def write(self, c, rel, text):
        (c.root / rel).parent.mkdir(parents=True, exist_ok=True)
        (c.root / rel).write_bytes(text.encode("utf-8"))

    def read(self, c, rel):
        return (c.root / rel).read_bytes().decode("utf-8")

    def sql(self, c, q, *a):
        (c.root / "data").mkdir(exist_ok=True)
        conn = sqlite3.connect(c.root / "data/app.db")
        try:
            rows = conn.execute(q, a).fetchall()
            conn.commit()
            return rows
        finally:
            conn.close()

    def test_the_other_computer_gets_everything(self):
        self.write(self.b, "data/.gitkeep", "")                                 # from the code repo: not data
        self.assertIsNone(self.b.join(self.url))
        self.assertEqual(self.read(self.b, "data/facts.yaml"), "a: ğ\r\n")
        self.assertFalse((self.b.root / "data/app.db.bak-before-x").exists())
        self.assertEqual(json.loads(self.read(self.b, "data/cvs/é.facts.json"))["base"], str(self.b.root / "data" / "cv.yaml"))
        path, report, note = self.sql(self.b, "SELECT * FROM reviews")[0]
        self.assertEqual(path, str(self.b.root / "data" / "covers" / "é.docx"))
        self.assertEqual(json.loads(report)["path"], path)
        self.assertIn(str(self.a.root), note)                                   # ordinary text is left alone
        self.assertEqual((self.notes(self.b) / "m.md").read_text(), "note")
        self.assertTrue((self.b.root / "conf/x.json").exists())
        self.assertFalse(self.b.mine())                                         # the first one stays in use

    def test_back_and_forth(self):
        self.b.join(self.url)
        self.assertIsNone(self.b.take_over())                                   # nothing was changed here: no backup
        self.a.tick()
        self.assertFalse(self.a.mine())
        self.sql(self.b, "INSERT INTO reviews VALUES ('new', NULL, NULL)")
        self.write(self.b, "data/cvs/new.txt", "x")
        (self.b.root / "data/facts.yaml").unlink()
        self.b.tick()
        self.assertIsNone(self.b.error)
        self.assertEqual(len(self.sql(self.a, "SELECT * FROM reviews")), 1)     # not before she switches
        self.assertIsNone(self.a.take_over())
        self.assertEqual(len(self.sql(self.a, "SELECT * FROM reviews")), 2)
        self.assertEqual(self.sql(self.a, "SELECT path FROM reviews")[0][0], str(self.a.root / "data" / "covers" / "é.docx"))
        self.assertTrue((self.a.root / "data/cvs/new.txt").exists())
        self.assertFalse((self.a.root / "data/facts.yaml").exists())
        self.assertTrue((self.a.root / "data/app.db.bak-before-x").exists())    # never synced, never touched
        self.b.tick()
        self.assertFalse(self.b.mine())

    def test_nothing_is_uploaded_when_nothing_changed(self):
        log = lambda: subprocess.run(["git", "rev-list", "--count", "main"], cwd=self.url, capture_output=True, text=True).stdout
        n = log()
        self.a.tick()
        self.a._seen = None
        self.a.tick()
        self.assertEqual((log(), self.a.error), (n, None))

    def test_changes_on_both_keep_a_copy(self):
        self.b.join(self.url)
        self.b.take_over()
        self.sql(self.b, "INSERT INTO reviews VALUES ('from b', NULL, NULL)")
        self.b.tick()
        self.sql(self.a, "INSERT INTO reviews VALUES ('from a', NULL, NULL)")   # changed while it was not in use
        self.write(self.a, "data/only-a.txt", "kept")
        kept = self.a.take_over()
        self.assertEqual([r[0] for r in self.sql(self.a, "SELECT path FROM reviews")][1:], ["from b"])
        conn = sqlite3.connect(kept / "data/app.db")
        self.assertEqual([r[0] for r in conn.execute("SELECT path FROM reviews")][1:], ["from a"])
        conn.close()
        self.b.take_over()
        self.assertEqual(self.read(self.b, "data/only-a.txt"), "kept")          # changed on one side only: it moves over
        self.assertFalse((self.b.root / "data/sync-backup").exists())

    def test_unsent_changes_of_a_computer_that_was_offline(self):
        self.b.join(self.url)
        gone = self.tmp / "away.git"
        Path(self.url).rename(gone)
        self.write(self.a, "data/late.txt", "1")
        self.a.tick()
        self.assertTrue(self.a.error)
        self.assertTrue(self.a.mine())                                          # works on without internet
        with self.assertRaises(SyncError):
            self.b.take_over()
        gone.rename(self.url)
        self.a.tick()
        self.assertIsNone(self.a.error)
        self.b.take_over()
        self.assertEqual(self.read(self.b, "data/late.txt"), "1")

    def test_existing_data_is_kept_when_joining(self):
        self.write(self.b, "data/facts.yaml", "mine")
        kept = self.b.join(self.url)
        self.assertEqual((kept / "data/facts.yaml").read_text(), "mine")

    def test_start_refuses_a_repo_with_data(self):
        with self.assertRaises(SyncError):
            self.b.start(self.url)


if __name__ == "__main__":
    unittest.main()
