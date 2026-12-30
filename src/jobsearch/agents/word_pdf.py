"""A PDF of a .docx, saved by the owner's Microsoft Word (Mac), so it looks exactly like the file they checked.
LibreOffice (pagecheck.export_pdf) draws the CV's heading lines in the wrong place.

None when Word is missing, not allowed to save, or silent for a minute (a macOS permission question nobody
answered): callers then use the .docx.
"""
from __future__ import annotations

import subprocess
import threading
from pathlib import Path

# Word may open and save files here without asking for each folder.
SHARED = Path.home() / "Library/Group Containers/UBF8T346G9.Office/jobsearch-pdf"
_LOCK = threading.Lock()        # Word handles one file at a time
# $1 = the .docx, $2 = its copy for Word, $3 = the PDF. Only this document is closed; Word quits if it was closed before.
_SH = """set -e
mkdir -p "$(dirname "$2")"; rm -f "$3"; cp "$1" "$2"
osascript - "$2" "$3" <<'EOF'
on run a
  set was_open to application "Microsoft Word" is running
  tell application "Microsoft Word"
    open POSIX file (item 1 of a)
    set d to active document
    if (name of d) is not (do shell script "basename " & quoted form of (item 1 of a)) then error "another document is in front"
    save as d file name (item 2 of a) file format format PDF
    close d saving no
    if not was_open then quit
  end tell
end run
EOF
rm -f "$2"
"""


def installed() -> bool:
    return Path("/Applications/Microsoft Word.app").exists()


def make(docx: Path) -> Path | None:
    """The PDF of this .docx (made again only when the .docx changed), or None."""
    docx = Path(docx)
    pdf = docx.parent / "pdf" / f"{docx.stem}.pdf"
    with _LOCK:
        if pdf.exists() and pdf.stat().st_mtime >= docx.stat().st_mtime:
            return pdf
        if not installed():
            return None
        out = SHARED / pdf.name
        try:
            subprocess.run(["/bin/sh", "-c", _SH, "sh", str(docx), str(SHARED / docx.name), str(out)],
                           check=True, capture_output=True, timeout=60)
            data = out.read_bytes()
            out.unlink()
        except (subprocess.SubprocessError, OSError):
            return None
        if not data.startswith(b"%PDF"):
            return None
        pdf.parent.mkdir(exist_ok=True)
        pdf.write_bytes(data)
        return pdf
