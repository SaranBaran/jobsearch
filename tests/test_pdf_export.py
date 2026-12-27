"""PDF export (owner, 2026-12-27): LibreOffice squeezes the heading line that Google Docs templates put
inside the heading paragraph (an inline horizontal rule at half line height). The PDF is made from a copy
where that line becomes a plain bottom border; the .docx itself is never changed."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import docx
from docx.oxml import parse_xml
from docx.oxml.ns import qn

from jobsearch.agents import pagecheck

HR_RUN = ('<w:r xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
          'xmlns:v="urn:schemas-microsoft-com:vml" xmlns:o="urn:schemas-microsoft-com:office:office">'
          '<w:pict><v:rect style="width:0.0pt;height:1.5pt" o:hr="t" o:hrstd="t" fillcolor="#A0A0A0" '
          'stroked="f"/></w:pict></w:r>')


def make_doc(path: Path):
    d = docx.Document()
    h = d.add_heading("EXPERIENCE", level=1)
    h.paragraph_format.line_spacing = 0.5
    h._p.append(parse_xml(HR_RUN))
    d.add_paragraph("Example Lab, Research Assistant")
    d.save(str(path))


class PdfReady(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.src = self.dir / "cv.docx"
        make_doc(self.src)

    def tearDown(self):
        self.tmp.cleanup()

    def test_inline_rule_becomes_border(self):
        d = docx.Document(str(self.src))
        pagecheck.pdf_ready(d)
        h = d.paragraphs[0]
        self.assertIsNone(h._p.find(".//" + qn("w:pict")))
        bottom = h._p.find(qn("w:pPr") + "/" + qn("w:pBdr") + "/" + qn("w:bottom"))
        self.assertIsNotNone(bottom)
        self.assertEqual(bottom.get(qn("w:color")), "A0A0A0")
        self.assertEqual(h.paragraph_format.line_spacing, 1.0)
        self.assertEqual(h.text, "EXPERIENCE")
        self.assertIsNone(d.paragraphs[1]._p.find(qn("w:pPr") + "/" + qn("w:pBdr")))

    def test_export_leaves_docx_alone(self):
        before = self.src.read_bytes()
        pdf = self.dir / "cv.pdf"

        def fake_run(cmd, **kw):                     # stands in for soffice: writes a PDF for the copy
            outdir = Path(cmd[cmd.index("--outdir") + 1])
            src = Path(cmd[-1])
            self.assertNotEqual(src, self.src)
            self.assertIsNone(docx.Document(str(src)).paragraphs[0]._p.find(".//" + qn("w:pict")))
            (outdir / (src.stem + ".pdf")).write_bytes(b"%PDF fake")
        with mock.patch.object(pagecheck, "find_soffice", return_value="soffice"), \
                mock.patch.object(pagecheck.subprocess, "run", side_effect=fake_run):
            self.assertEqual(pagecheck.export_pdf(self.src, pdf), pdf)
        self.assertEqual(pdf.read_bytes(), b"%PDF fake")
        self.assertEqual(self.src.read_bytes(), before)

    def test_export_without_soffice(self):
        with mock.patch.object(pagecheck, "find_soffice", return_value=None):
            self.assertIsNone(pagecheck.export_pdf(self.src, self.dir / "cv.pdf"))
