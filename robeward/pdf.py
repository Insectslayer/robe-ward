"""PDF inspection and rendering with pypdfium2, plus paper-size naming.

PDFium is not thread-safe and FastAPI runs sync routes in a thread pool, so every pypdfium2 call
in the app goes through ``_LOCK`` (use ``pdfium_lock()`` if another module ever needs PDFium).
"""

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c
from PIL import Image

from robeward.filetypes import RejectedFile

_LOCK = threading.Lock()

MM_PER_PT = 25.4 / 72
#: Default cap on rendered pixels (bounds memory and time for A0 pages).
DEFAULT_MAX_PIXELS = 4_000_000
NBSP = " "

MSG_BAD_PDF = "Soubor PDF je poškozený nebo ho nelze otevřít."
MSG_ENCRYPTED_PDF = "Soubor PDF je chráněný heslem."
MSG_EMPTY_PDF = "Soubor PDF nemá žádné stránky."

#: Named paper sizes (short side, long side) in mm, matched in either orientation.
PAPER_SIZES: tuple[tuple[str, float, float], ...] = (
    ("A0", 841, 1189),
    ("A1", 594, 841),
    ("A2", 420, 594),
    ("A3", 297, 420),
    ("A4", 210, 297),
    ("US Letter", 215.9, 279.4),
)
PAPER_TOLERANCE_MM = 2.0


@dataclass(frozen=True)
class PdfInfo:
    page_count: int
    page_width_mm: float  # of the first page
    page_height_mm: float


@contextmanager
def pdfium_lock() -> Iterator[None]:
    """Hold the process-wide PDFium lock."""
    with _LOCK:
        yield


@contextmanager
def _open(path: str | Path) -> Iterator[pdfium.PdfDocument]:
    """Open a document (caller holds the lock); load errors become ``RejectedFile``."""
    try:
        doc = pdfium.PdfDocument(str(path))
    except pdfium.PdfiumError as exc:
        if exc.err_code == pdfium_c.FPDF_ERR_PASSWORD:
            raise RejectedFile(MSG_ENCRYPTED_PDF) from exc
        raise RejectedFile(MSG_BAD_PDF) from exc
    try:
        yield doc
    finally:
        doc.close()


def inspect(path: str | Path) -> PdfInfo:
    """Page count and first-page size of a PDF; ``RejectedFile`` if it can't be read."""
    with _LOCK, _open(path) as doc:
        count = len(doc)
        if count < 1:
            raise RejectedFile(MSG_EMPTY_PDF)
        try:
            page = doc[0]
            width_pt, height_pt = page.get_size()
            page.close()
        except pdfium.PdfiumError as exc:
            raise RejectedFile(MSG_BAD_PDF) from exc
    return PdfInfo(count, round(width_pt * MM_PER_PT, 2), round(height_pt * MM_PER_PT, 2))


def render_page(
    path: str | Path,
    page_index: int,
    max_width_px: int,
    max_pixels: int = DEFAULT_MAX_PIXELS,
) -> Image.Image:
    """Render page ``page_index`` (0-based) to an RGB image ``max_width_px`` wide.

    The scale is reduced further so the image has at most ``max_pixels`` pixels. Raises
    ``IndexError`` for a page that doesn't exist and ``RejectedFile`` for an unreadable PDF.
    """
    with _LOCK, _open(path) as doc:
        if not 0 <= page_index < len(doc):
            raise IndexError(f"page {page_index} out of range")
        page = doc[page_index]
        try:
            width_pt, height_pt = page.get_size()
            scale = max_width_px / width_pt
            pixels = width_pt * height_pt * scale * scale
            if pixels > max_pixels:
                # 0.99: PDFium rounds the bitmap size up.
                scale *= (max_pixels / pixels) ** 0.5 * 0.99
            bitmap = page.render(scale=scale, may_draw_forms=False)
            image = bitmap.to_pil().convert("RGB")  # convert() copies out of PDFium memory
            bitmap.close()
        except pdfium.PdfiumError as exc:
            raise RejectedFile(MSG_BAD_PDF) from exc
        finally:
            page.close()
    return image


# --- paper sizes --------------------------------------------------------------------------------


def _matches(short: float, long: float, size_short: float, size_long: float) -> bool:
    return (abs(short - size_short) <= PAPER_TOLERANCE_MM
            and abs(long - size_long) <= PAPER_TOLERANCE_MM)


def paper_size_name(width_mm: float, height_mm: float) -> str:
    """"A0" … "A4" or "US Letter" (either orientation, ±2 mm), else e.g. "500 × 700 mm"."""
    short, long = sorted((width_mm, height_mm))
    for name, size_short, size_long in PAPER_SIZES:
        if _matches(short, long, size_short, size_long):
            return name
    return f"{_fmt_mm(width_mm)}{NBSP}×{NBSP}{_fmt_mm(height_mm)}{NBSP}mm"


def _fmt_mm(value: float) -> str:
    """Whole millimetres, Czech style (non-breaking space as thousands separator)."""
    return f"{round(value):,}".replace(",", NBSP)


def is_larger_than_a3(width_mm: float, height_mm: float) -> bool:
    """True if the page exceeds A3 (297 × 420 mm, either orientation) beyond the tolerance."""
    short, long = sorted((width_mm, height_mm))
    return short > 297 + PAPER_TOLERANCE_MM or long > 420 + PAPER_TOLERANCE_MM
