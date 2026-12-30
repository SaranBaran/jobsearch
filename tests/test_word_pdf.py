"""PDFs made by the owner's own Word (LibreOffice draws the headings wrong). Word itself is faked here."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from jobsearch.agents import word_pdf


class WordPdf(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.src = Path(tmp.name) / "covers" / "org-a.docx"
        self.src.parent.mkdir()
        self.src.write_bytes(b"docx")
        self.calls, self.result = [], b"%PDF-1.7 word"
        for p in (mock.patch.object(word_pdf, "SHARED", Path(tmp.name) / "shared"),
                  mock.patch.object(word_pdf, "installed", lambda: True),
                  mock.patch.object(word_pdf.subprocess, "run", self.word)):
            p.start()
            self.addCleanup(p.stop)

    def word(self, cmd, **kw):
        self.calls.append(cmd)
        self.assertGreater(kw["timeout"], 0)             # a permission pop-up must not hang the app
        if isinstance(self.result, Exception):
            raise self.result
        Path(cmd[-1]).parent.mkdir(parents=True, exist_ok=True)
        Path(cmd[-1]).write_bytes(self.result)

    def test_makes_it_once_and_again_after_a_change(self):
        pdf = word_pdf.make(self.src)
        self.assertEqual((pdf.name, pdf.read_bytes()), ("org-a.pdf", self.result))
        self.assertNotEqual(pdf.parent, self.src.parent)  # `tailor make` writes LibreOffice's PDF next to the .docx
        self.assertEqual(word_pdf.make(self.src), pdf)
        self.assertEqual(len(self.calls), 1)
        later = pdf.stat().st_mtime + 5
        os.utime(self.src, (later, later))
        word_pdf.make(self.src)
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.src.read_bytes(), b"docx")

    def test_word_failing_gives_none(self):
        for bad in (subprocess.TimeoutExpired("x", 1), subprocess.CalledProcessError(1, "x"), OSError(), b"not a pdf"):
            self.result = bad
            self.assertIsNone(word_pdf.make(self.src), bad)


if __name__ == "__main__":
    unittest.main()
