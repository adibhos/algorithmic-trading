"""Render docs/research_note.md to docs/research_note.pdf.

Usage:  pip install -e ".[note]" && python scripts/build_research_note.py
"""

from __future__ import annotations

import sys
from pathlib import Path

import markdown
from reportlab.lib.fonts import addMapping
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from xhtml2pdf import default, pisa

DOCS = Path(__file__).resolve().parents[1] / "docs"
FONTS = Path("C:/Windows/Fonts")
REPO = "https://github.com/adibhos/algorithmic-trading"
FACES = {(0, 0): "georgia.ttf", (1, 0): "georgiab.ttf", (0, 1): "georgiai.ttf", (1, 1): "georgiaz.ttf"}
CSS = """
@page { size: letter; margin: 0.6in 0.7in;
        @frame footer { -pdf-frame-content: foot; bottom: 0.3in; height: 0.25in;
                        margin-left: 0.7in; margin-right: 0.7in; } }
body { font-family: Body; font-size: 10.2pt; line-height: 1.32; color: #111111; }
h1 { font-size: 16pt; line-height: 1.2; margin: 0 0 4pt 0; }
h2 { -pdf-keep-with-next: true; font-size: 12.5pt; margin: 12pt 0 3pt 0;
     padding-bottom: 1pt; border-bottom: 0.75pt solid #999999; }
p { margin: 3pt 0 3pt 0; }
li { margin: 1pt 0; }
table { width: 100%; margin: 5pt 0; font-size: 8.8pt; }
th { border-bottom: 1pt solid #444444; padding: 2pt 4pt; text-align: left; vertical-align: top; }
td { border-bottom: 0.5pt solid #cccccc; padding: 2pt 4pt; vertical-align: top; }
pre { font-family: Courier; font-size: 8pt; background-color: #f3f3f3; padding: 5pt; }
code { font-family: Courier; font-size: 9pt; }
a { color: #1a4d8f; text-decoration: none; }
#foot { font-size: 8pt; color: #777777; text-align: center; }
"""


def main() -> int:
    src = (DOCS / "research_note.md").read_text(encoding="utf-8")
    body = markdown.markdown(src, extensions=["tables", "fenced_code"])
    # images: absolute paths, scaled to the text width
    body = body.replace("<img alt=", '<img width="490" alt=')
    body = body.replace('src="results/', f'src="{DOCS.as_posix()}/results/')
    body = body.replace('href="methodology.md"', f'href="{REPO}/blob/main/docs/methodology.md"')   # PDF: absolute links
    if all((FONTS / f).exists() for f in FACES.values()):     # Georgia (Windows): has the minus sign etc.
        for (bold, italic), f in FACES.items():
            name = f"body-{bold}{italic}"
            pdfmetrics.registerFont(TTFont(name, str(FONTS / f)))
            addMapping("body", bold, italic, name)
        default.DEFAULT_FONT["body"] = "body-00"
    else:                                                       # built-in Times lacks a few glyphs
        default.DEFAULT_FONT["body"] = "Times-Roman"
        body = body.replace("−", "-").replace("≥", ">=")
    html = (f"<html><head><meta charset='utf-8'><style>{CSS}</style></head><body>{body}"
            f"<div id='foot'>Pairs-trading research note · page <pdf:pagenumber/></div></body></html>")
    out = DOCS / "research_note.pdf"
    with out.open("wb") as fh:
        status = pisa.CreatePDF(html, dest=fh, encoding="utf-8")
    if status.err:
        print(f"PDF render reported {status.err} errors")
        return 1
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
