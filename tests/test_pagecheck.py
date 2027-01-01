"""Page counts are remembered per file content, so the same file is not converted again. No LibreOffice needed."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import urlparse
from urllib.request import url2pathname

from jobsearch.agents import pagecheck


class PageCounts(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.converted, self.profiles = [], []
        for p in (mock.patch.object(pagecheck, "find_soffice", return_value="soffice"),
                  mock.patch.object(pagecheck.subprocess, "run", side_effect=self.soffice),
                  mock.patch.dict(pagecheck._seen, clear=True), mock.patch.object(pagecheck, "_warm", None)):
            p.start()
            self.addCleanup(p.stop)

    def soffice(self, cmd, **kw):
        out = Path(cmd[cmd.index("--outdir") + 1])
        profile = Path(url2pathname(urlparse(cmd[1].split("=", 1)[1]).path))
        self.profiles.append((profile, (profile / "settings").exists()))
        profile.mkdir(exist_ok=True)
        (profile / "settings").write_text("made by LibreOffice")
        for d in map(Path, cmd[cmd.index("--outdir") + 2:]):
            self.converted.append(d.name)
            if d.read_bytes() != b"broken":
                (out / (d.stem + ".pdf")).write_bytes(b"/Count " + d.read_bytes())

    def file(self, name, content):
        (self.dir / name).write_bytes(content)
        return self.dir / name

    def test_same_content_is_converted_once(self):
        a, b = self.file("a.docx", b"1"), self.file("b.docx", b"2")
        self.assertEqual(pagecheck.page_counts([a, b]), [1, 2])
        self.assertEqual(pagecheck.page_counts([b, self.file("c.docx", b"3"), a]), [2, 3, 1])
        self.assertEqual(self.converted, ["a.docx", "b.docx", "c.docx"])

    def test_later_starts_get_their_own_copy_of_the_first_profile(self):
        for i in range(3):
            pagecheck.page_count(self.file(f"{i}.docx", str(i + 1).encode()))
        self.assertEqual([ready for _, ready in self.profiles], [False, True, True])
        self.assertEqual(len({p for p, _ in self.profiles}), 3)     # never shared: LibreOffice locks a profile

    def test_an_edited_file_is_counted_again(self):
        a = self.file("a.docx", b"1")
        pagecheck.page_count(a)
        self.file("a.docx", b"2")
        self.assertEqual(pagecheck.page_count(a), 2)

    def test_a_failed_count_is_not_remembered(self):
        a = self.file("a.docx", b"broken")
        self.assertIsNone(pagecheck.page_count(a))
        self.assertIsNone(pagecheck.page_count(a))
        self.assertEqual(self.converted, ["a.docx", "a.docx"])
