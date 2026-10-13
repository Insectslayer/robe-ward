"""Fixture PDFs generated on the fly (no binary files in the repo)."""

from __future__ import annotations

from pathlib import Path

import pypdfium2 as pdfium

PT_PER_MM = 72 / 25.4

# Portrait sizes in mm.
A4 = (210, 297)
LETTER = (215.9, 279.4)
A0 = (841, 1189)
A1 = (594, 841)


def make_pdf(path: Path, size_mm: tuple[float, float] = A4, pages: int = 1,
             landscape: bool = False) -> Path:
    """Write a PDF with `pages` blank pages of the given size; returns the path."""
    w, h = size_mm
    if landscape:
        w, h = h, w
    doc = pdfium.PdfDocument.new()
    try:
        for _ in range(pages):
            doc.new_page(w * PT_PER_MM, h * PT_PER_MM)
        path.parent.mkdir(parents=True, exist_ok=True)
        doc.save(path)
    finally:
        doc.close()
    return path


def pdf_bytes(tmp_path: Path, name: str = "pattern.pdf", **kwargs) -> bytes:
    return make_pdf(tmp_path / "src" / name, **kwargs).read_bytes()
