"""Page count of a .docx, by converting it to PDF with LibreOffice (soffice) and counting pages.

Why soffice: python-docx has no layout engine, so it cannot tell whether a CV spills onto page 2.
LibreOffice lays the document out the way a reader's word processor would.

Returns None when soffice is not installed, so callers can say "not checked" instead of guessing.
"""
from __future__ import annotations

import hashlib
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from ..config import settings

_MAC_APP = "/Applications/LibreOffice.app/Contents/MacOS/soffice"
_WIN_APP = r"C:\Program Files\LibreOffice\program\soffice.com"      # .com waits until the file is written


def find_soffice() -> str | None:
    configured = settings.get("tailor", {}).get("soffice")
    for candidate in (configured, shutil.which("soffice"), shutil.which("libreoffice"), _MAC_APP, _WIN_APP):
        if candidate and Path(candidate).exists():
            return candidate
    return None


def count_pdf_pages(pdf: bytes) -> int | None:
    """Count pages in a PDF without a PDF library.

    Prefer the page tree's /Count (the root /Pages object holds the total, so take the max).
    Fall back to counting /Type /Page objects. None if neither is readable (compressed streams).
    """
    counts = [int(n) for n in re.findall(rb"/Count\s+(\d+)", pdf)]
    if counts:
        return max(counts)
    pages = len(re.findall(rb"/Type\s*/Page(?![a-zA-Z])", pdf))
    return pages or None


_seen: dict[str, int] = {}         # sha256 of a .docx -> its page count (the same file is checked up to 3 times)


def page_counts(docx_paths: list[Path], timeout: int = 600) -> list[int | None]:
    """Page counts for several files with one soffice start (startup takes most of the time).
    Files must have different names. All None when soffice is not installed."""
    soffice = find_soffice()
    if not soffice or not docx_paths:
        return [None] * len(docx_paths)
    keys = [hashlib.sha256(Path(d).read_bytes()).hexdigest() for d in docx_paths]
    new = {k: d for k, d in zip(keys, docx_paths) if k not in _seen}
    if new:
        counts = _convert_and_count(soffice, list(new.values()), timeout)
        _seen.update({k: n for k, n in zip(new, counts) if n is not None})
    return [_seen.get(k) for k in keys]


_warm: tempfile.TemporaryDirectory | None = None      # a LibreOffice profile that is already set up


def _keep_warm(profile: Path) -> None:
    """Remember a copy of a used profile: a new one takes LibreOffice about 10 seconds to set up, every time."""
    global _warm
    if _warm is None and profile.exists():
        keep = tempfile.TemporaryDirectory()
        shutil.copytree(profile, Path(keep.name, "profile"))
        _warm = keep


def _convert_and_count(soffice: str, docx_paths: list[Path], timeout: int) -> list[int | None]:
    with tempfile.TemporaryDirectory() as tmp:
        # A private LibreOffice profile, so a LibreOffice window you have open doesn't block this.
        profile = Path(tmp, "profile")
        if _warm:
            shutil.copytree(Path(_warm.name, "profile"), profile)
        subprocess.run(
            [soffice, f"-env:UserInstallation={profile.as_uri()}", "--headless",
             "--convert-to", "pdf", "--outdir", tmp, *map(str, docx_paths)],
            check=True, capture_output=True, timeout=timeout,
        )
        _keep_warm(profile)
        out = []
        for d in docx_paths:
            pdf = Path(tmp) / (Path(d).stem + ".pdf")
            out.append(count_pdf_pages(pdf.read_bytes()) if pdf.exists() else None)
        return out


def page_count(docx_path: Path, timeout: int = 180) -> int | None:
    return page_counts([Path(docx_path)], timeout)[0]


# ---------------------------------------------------------------- PDF export

_VML_O = "urn:schemas-microsoft-com:office:office"


def pdf_ready(doc) -> None:
    """Make a python-docx Document look in LibreOffice the way it looks in Word.

    Google Docs templates draw each heading's line as an inline horizontal rule (a VML rect with o:hr)
    inside the heading paragraph, at half line height. Word draws it under the text; LibreOffice pulls it
    up through the text. Here each such rule becomes a plain grey bottom border at single line height.
    Only for the PDF copy: the .docx the owner opens is never changed."""
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    for p in doc.paragraphs:
        rules = [r for r in p._p.findall(qn("w:r"))
                 if any(el.get(f"{{{_VML_O}}}hr") == "t" for el in r.iter())]
        if not rules:
            continue
        color = "A0A0A0"
        for r in rules:
            for el in r.iter():
                if el.get("fillcolor"):
                    color = el.get("fillcolor").lstrip("#").upper()
            p._p.remove(r)
        p.paragraph_format.line_spacing = 1.0
        pPr = p._p.get_or_add_pPr()
        border = OxmlElement("w:pBdr")
        bottom = OxmlElement("w:bottom")
        for k, v in (("val", "single"), ("sz", "12"), ("space", "1"), ("color", color)):
            bottom.set(qn(f"w:{k}"), v)
        border.append(bottom)
        # pBdr comes before shd/tabs/spacing in a pPr (OOXML order); after pStyle/keepNext etc.
        later = [el for el in pPr if el.tag in {qn(t) for t in
                 ("w:shd", "w:tabs", "w:suppressAutoHyphens", "w:spacing", "w:ind", "w:jc", "w:rPr")}]
        if later:
            later[0].addprevious(border)
        else:
            pPr.append(border)


def export_pdf(docx_path: Path, pdf_path: Path, timeout: int = 180) -> Path | None:
    """Write pdf_path from a pdf_ready() copy of docx_path. None when soffice is not installed."""
    import docx

    soffice = find_soffice()
    if not soffice:
        return None
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / (Path(pdf_path).stem + ".docx")
        doc = docx.Document(str(docx_path))
        pdf_ready(doc)
        doc.save(str(copy))
        profile = Path(tmp, "profile").as_uri()
        subprocess.run([soffice, f"-env:UserInstallation={profile}", "--headless",
                        "--convert-to", "pdf", "--outdir", tmp, str(copy)],
                       check=True, capture_output=True, timeout=timeout)
        shutil.copyfile(Path(tmp) / (copy.stem + ".pdf"), pdf_path)
    return Path(pdf_path)
