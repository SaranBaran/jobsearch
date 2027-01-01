"""The move to a Windows computer: what is packed, and that saved paths point at the new place."""
import json
import sqlite3
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

from jobsearch import config, keys
from scripts import pack_windows, restore_data

OLD = "/Users/someone/work/jobsearch"


class Move(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.old, self.home, self.new = self.tmp / "old", self.tmp / "home", self.tmp / "new"
        for p, text in (("data/facts.yaml", "a: ğ"), ("data/app.db.bak-before-x", "old"), ("scripts/setup_windows.ps1", "x"),
                        ("data/cvs/a.facts.json", json.dumps({"base_path": f"{OLD}/data/cv_base.yaml", "job": "x"}))):
            (self.old / p).parent.mkdir(parents=True, exist_ok=True)
            (self.old / p).write_text(text, encoding="utf-8")
        c = sqlite3.connect(self.old / "data/app.db")
        c.execute("CREATE TABLE reviews (path TEXT, report TEXT, note TEXT, n INTEGER)")
        c.execute("INSERT INTO reviews VALUES (?, ?, ?, 1)", (f"{OLD}/data/covers/é.docx", json.dumps({"path": f"{OLD}/data/x", "l": [1]}),
                                                             f"see {OLD}/data"))
        c.commit()
        c.close()

    def test_pack_and_restore(self):
        z = pack_windows.pack(self.old, self.home, self.tmp / "p.zip", "main")
        names = zipfile.ZipFile(z).namelist()
        self.assertFalse([n for n in names if ".bak" in n])
        self.assertTrue({f"jobsearch-windows/{n}" for n in ("setup.cmd", "setup.ps1", "package.json", "private/data/app.db")} <= set(names))
        zipfile.ZipFile(z).extractall(self.tmp / "out")
        private = self.tmp / "out/jobsearch-windows/private"
        self.assertIn("in place", restore_data.restore(private, self.new, OLD))
        c = sqlite3.connect(self.new / "data/app.db")
        path, report, note, n = c.execute("SELECT * FROM reviews").fetchone()
        c.close()
        self.assertEqual(path, str(self.new / "data" / "covers" / "é.docx"))
        self.assertEqual(json.loads(report), {"path": str(self.new / "data" / "x"), "l": [1]})
        self.assertEqual((note, n), (f"see {OLD}/data", 1))                       # ordinary text is left alone
        self.assertEqual((self.new / "data/facts.yaml").read_text(encoding="utf-8"), "a: ğ")
        self.assertEqual(json.loads((self.new / "data/cvs/a.facts.json").read_text(encoding="utf-8"))["base_path"], str(self.new / "data" / "cv_base.yaml"))
        self.assertIn("nothing copied", restore_data.restore(private, self.new, OLD))   # never over newer data

    def test_this_computers_settings_win(self):
        (self.tmp / "config").mkdir()
        (self.tmp / "config/settings.toml").write_text('[llm]\nmodel = "a"\nreasoning_effort = "none"\n', encoding="utf-8")
        (self.tmp / "config/settings.local.toml").write_text('[llm]\nmodel = "b"\n', encoding="utf-8")
        llm = config.load_settings(self.tmp)["llm"]
        self.assertEqual((llm["model"], llm["reasoning_effort"]), ("b", "none"))

    def test_keys(self):
        with mock.patch.object(keys, "WINDOWS", True), mock.patch.object(keys, "_win_read", return_value="k") as r:
            self.assertEqual(keys.read("s", "a"), "k")
        r.assert_called_once_with("s:a")

    def test_time_zones_are_known(self):
        self.assertEqual(str(ZoneInfo("Europe/Berlin")), "Europe/Berlin")     # Windows needs the tzdata package

    @unittest.skipUnless(keys.WINDOWS, "Windows only")
    def test_windows_password_store(self):
        target = "jobsearch-selftest:x"
        keys._win_write(target, "x", "abc def ğ")
        self.assertEqual(keys._win_read(target), "abc def ğ")
        self.assertIsNone(keys._win_read(target + "-missing"))


if __name__ == "__main__":
    unittest.main()
