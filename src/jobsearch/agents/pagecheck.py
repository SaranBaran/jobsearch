"""Page count of a .docx, by converting it to PDF with LibreOffice (soffice) and counting pages.

Why soffice: python-docx has no layout engine, so it cannot tell whether a CV spills onto page 2.
LibreOffice lays the document out the way a reader's word processor would.

Returns None when soffice is not installed, so callers can say "not checked" instead of guessing.
"""
from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from ..config import settings

_MAC_APP = "/Applications/LibreOffice.app/Contents/MacOS/soffice"


def find_soffice() -> str | None:
    configured = settings.get("tailor", {}).get("soffice")
    for candidate in (configured, shutil.which("soffice"), shutil.which("libreoffice"), _MAC_APP):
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


def page_counts(docx_paths: list[Path], timeout: int = 600) -> list[int | None]:
    """Page counts for several files with one soffice start (startup takes most of the time).
    Files must have different names. All None when soffice is not installed."""
    soffice = find_soffice()
    if not soffice or not docx_paths:
        return [None] * len(docx_paths)
    with tempfile.TemporaryDirectory() as tmp:
        # A private LibreOffice profile, so a LibreOffice window you have open doesn't block this.
        profile = Path(tmp, "profile").as_uri()
        subprocess.run(
            [soffice, f"-env:UserInstallation={profile}", "--headless",
             "--convert-to", "pdf", "--outdir", tmp, *map(str, docx_paths)],
            check=True, capture_output=True, timeout=timeout,
        )
        out = []
        for d in docx_paths:
            pdf = Path(tmp) / (Path(d).stem + ".pdf")
            out.append(count_pdf_pages(pdf.read_bytes()) if pdf.exists() else None)
        return out


def page_count(docx_path: Path, timeout: int = 180) -> int | None:
    return page_counts([Path(docx_path)], timeout)[0]
