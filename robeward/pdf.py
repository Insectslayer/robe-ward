"""PDF validation, inspection, page rendering (pypdfium2) and paper-size naming.

PDFium is not thread-safe, and routes run in a thread pool, so every PDFium call is
made while holding `_LOCK`.
"""

from __future__ import annotations

import io
import threading
from dataclasses import dataclass
from pathlib import Path

import pypdfium2 as pdfium

from robeward.i18n import N_, _, format_number

_LOCK = threading.Lock()

MM_PER_PT = 25.4 / 72
# Upper bound for rendered bitmaps (e.g. an A0 page at a large width).
MAX_RENDER_PIXELS = 6_000_000
PAPER_TOLERANCE_MM = 2.0

# Portrait (width, height) in mm.
PAPER_SIZES: list[tuple[str, float, float]] = [
    ("A0", 841, 1189),
    ("A1", 594, 841),
    ("A2", 420, 594),
    ("A3", 297, 420),
    ("A4", 210, 297),
    (N_("US Letter"), 215.9, 279.4),
]
_TRANSLATED_PAPER = {"US Letter"}


class InvalidPdf(Exception):
    pass


class RenderError(Exception):
    """A page of a stored PDF can't be rendered (e.g. the file was damaged on disk)."""


@dataclass(frozen=True)
class PdfInfo:
    page_count: int
    page_width_mm: float | None
    page_height_mm: float | None


def has_pdf_magic(path: Path) -> bool:
    """`%PDF-` within the first 1 KiB (as tolerated by common readers)."""
    with path.open("rb") as f:
        return b"%PDF-" in f.read(1024)


def inspect(path: Path) -> PdfInfo:
    """Validate (magic bytes + PDFium can open it) and read page count and first-page size.

    Raises InvalidPdf.
    """
    try:
        if not has_pdf_magic(path):
            raise InvalidPdf("not a PDF file")
    except OSError as exc:
        raise InvalidPdf(str(exc)) from exc
    with _LOCK:
        try:
            doc = pdfium.PdfDocument(path)
        except pdfium.PdfiumError as exc:
            raise InvalidPdf(str(exc)) from exc
        try:
            count = len(doc)
            if count < 1:
                raise InvalidPdf("PDF has no pages")
            w_pt, h_pt = doc.get_page_size(0)
        finally:
            doc.close()
    return PdfInfo(count, round(w_pt * MM_PER_PT, 1), round(h_pt * MM_PER_PT, 1))


def render_page(path: Path, page_index: int, width: int,
                max_pixels: int = MAX_RENDER_PIXELS):
    """Render a 0-based page to a PIL image `width` px wide (fewer if the bitmap would
    exceed `max_pixels`). Raises IndexError for a page out of range, RenderError if the
    file or page can't be rendered."""
    with _LOCK:
        try:
            doc = pdfium.PdfDocument(path)
        except pdfium.PdfiumError as exc:
            raise RenderError(str(exc)) from exc
        try:
            if not 0 <= page_index < len(doc):
                raise IndexError(page_index)
            page = doc[page_index]
            try:
                w_pt, h_pt = page.get_size()
                rotation = page.get_rotation()
                if rotation in (90, 270):
                    w_pt, h_pt = h_pt, w_pt
                scale = width / w_pt
                if (w_pt * scale) * (h_pt * scale) > max_pixels:
                    scale = (max_pixels / (w_pt * h_pt)) ** 0.5
                image = page.render(scale=scale).to_pil()
            except pdfium.PdfiumError as exc:
                raise RenderError(str(exc)) from exc
            finally:
                page.close()
        finally:
            doc.close()
    return image


def render_page_webp(path: Path, page_index: int, width: int,
                     max_pixels: int = MAX_RENDER_PIXELS, quality: int = 80) -> bytes:
    image = render_page(path, page_index, width, max_pixels)
    if image.mode not in ("RGB", "RGBA"):
        image = image.convert("RGB")
    buf = io.BytesIO()
    image.save(buf, format="WEBP", quality=quality, method=4)
    return buf.getvalue()


# --- paper sizes -------------------------------------------------------------------------

def _matches(w: float, h: float, pw: float, ph: float, tol: float) -> bool:
    return ((abs(w - pw) <= tol and abs(h - ph) <= tol)
            or (abs(w - ph) <= tol and abs(h - pw) <= tol))


def paper_size_key(w_mm: float | None, h_mm: float | None) -> str | None:
    """'A0'…'A4' or 'US Letter' when within ±2 mm in either orientation, else None."""
    if not w_mm or not h_mm:
        return None
    for name, pw, ph in PAPER_SIZES:
        if _matches(w_mm, h_mm, pw, ph, PAPER_TOLERANCE_MM):
            return name
    return None


def paper_size_name(w_mm: float | None, h_mm: float | None) -> str:
    """Localized display name: 'A4', 'US Letter' or e.g. '600 × 900 mm'."""
    if not w_mm or not h_mm:
        return ""
    key = paper_size_key(w_mm, h_mm)
    if key:
        return _(key) if key in _TRANSLATED_PAPER else key
    return _("%(width)s × %(height)s mm") % {
        "width": format_number(round(w_mm)), "height": format_number(round(h_mm))}


def is_large_format(w_mm: float | None, h_mm: float | None) -> bool:
    """First page at least A1 (in either orientation, with the usual tolerance)."""
    if not w_mm or not h_mm:
        return False
    short, long = sorted((w_mm, h_mm))
    return short >= 594 - PAPER_TOLERANCE_MM and long >= 841 - PAPER_TOLERANCE_MM


def is_home_print(w_mm: float | None, h_mm: float | None) -> bool:
    return paper_size_key(w_mm, h_mm) in ("A4", "US Letter")
