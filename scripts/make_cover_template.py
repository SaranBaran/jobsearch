"""One-time builder for templates/cover_letter.docx (run again only to change the letter's format).

All cover letter formatting lives in that .docx; coverletter.py only clones its paragraphs and
replaces text, the same rule as the CV Tailor. The format follows Brown's "Writing a Cover Letter"
(resources/): 12-point Times New Roman, 1-inch margins, justified text, and the same heading as
the resume. So the letter starts from Brown's resume template: its page header (name, contact)
is kept, its body is replaced.

Paragraphs, in order (coverletter.PROTO uses these indexes):
  0 date   1 recipient line   2 gap   3 salutation   4 body paragraph   5 closing   6 signature
Run: python scripts/make_cover_template.py
"""
import sys
from pathlib import Path

import docx
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Inches, Pt

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from jobsearch.agents.tailor import _drop_instruction_page  # noqa: E402

SRC = ROOT / "resources" / "Brown Fillable Resume Template -- MAKE A COPY!(1).docx"
OUT = ROOT / "templates" / "cover_letter.docx"


def main() -> None:
    doc = docx.Document(str(SRC))
    body = doc.element.body
    for child in list(body):
        if not child.tag.endswith("}sectPr"):
            body.remove(child)
    _drop_instruction_page(doc)
    sec = doc.sections[0]
    sec.top_margin = sec.bottom_margin = sec.left_margin = sec.right_margin = Inches(1)

    def para(text, align=WD_ALIGN_PARAGRAPH.LEFT, after=0):
        p = doc.add_paragraph()
        p.alignment = align
        p.paragraph_format.space_before = Pt(0)
        p.paragraph_format.space_after = Pt(after)
        p.paragraph_format.line_spacing = 1.0
        r = p.add_run(text)
        r.font.name = "Times New Roman"
        r.font.size = Pt(12)
        r._r.get_or_add_rPr().get_or_add_rFonts().set(
            "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}eastAsia", "Times New Roman")
        return p

    para("December 1, 2026", after=12)                               # 0 date
    para("Recipient line (name, title, organization, address)")      # 1 recipient line
    para("")                                                         # 2 gap
    para("Dear Hiring Committee,", after=12)                         # 3 salutation
    para("Body paragraph.", WD_ALIGN_PARAGRAPH.JUSTIFY, after=12)    # 4 body
    para("Sincerely,")                                               # 5 closing
    para("Your Name")                                                # 6 signature
    OUT.parent.mkdir(exist_ok=True)
    doc.save(str(OUT))
    print("Wrote", OUT)


if __name__ == "__main__":
    main()
