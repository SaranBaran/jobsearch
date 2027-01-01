"""What differs between computers: this computer's own settings, its password store, its time zones, and the page shown
while the other computer is in use."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from jobsearch import config, datasync, keys
from jobsearch.agents.extension import ORIGIN
from jobsearch.web.app import create_app


class FakeSync:
    def __init__(self, mine):
        self.is_mine, self.active = mine, {"name": "Mac", "saved": "2026-01-02T10:30+00:00"}
        self.checked, self.ticks, self.fail = 0.0, 0, False

    def tick(self):
        import time
        self.ticks, self.checked = self.ticks + 1, time.time()

    def mine(self):
        return self.is_mine

    def take_over(self):
        if self.fail:
            raise datasync.SyncError("no internet")
        self.is_mine = True

    def run(self):
        pass


class OtherComputer(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def client(self, sync):
        return TestClient(create_app(self.tmp / "t.db", allowed_hosts=("testserver",), sync=sync), follow_redirects=False)

    def test_pages_wait_until_she_switches(self):
        sync = FakeSync(mine=False)
        c = self.client(sync)
        for path in ("/today", "/people"):
            self.assertIn("In use on your Mac", c.get(path).text)
        self.assertIn("In use on your Mac", c.post("/today/more").text)               # nothing happens here
        r = c.post("/ext/job", json={"url": "https://x.example"}, headers={"origin": ORIGIN}).json()
        self.assertIn("in use on your Mac", r["text"])
        sync.fail = True
        self.assertIn("no internet", c.post("/sync/here").text)
        sync.fail = False
        self.assertIn("/today", c.post("/sync/here").headers["location"])
        self.assertNotIn("In use on your", c.get("/answers").text)

    def test_asks_again_after_a_sleep(self):
        sync = FakeSync(mine=True)
        c = self.client(sync)
        c.get("/answers")
        self.assertEqual(sync.ticks, 1)
        sync.checked, sync.is_mine = 0.0, False
        self.assertIn("In use on your Mac", c.get("/answers").text)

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
