"""Page thumbnails: rendered on demand from the stored PDF and cached on disk
(`cache/thumbs/<file_id>/p<page>-<width>.webp`). The cache is safe to delete."""

from __future__ import annotations

import logging
from pathlib import Path

from robeward import pdf, storage
from robeward.config import Config

log = logging.getLogger(__name__)

ALLOWED_WIDTHS = (160, 320, 640, 1280)
DEFAULT_WIDTH = 320
COVER_WIDTH = 640


def clamp_width(requested: int | None) -> int:
    """The smallest allowed width ≥ requested (the largest one if none is)."""
    if not requested or requested <= 0:
        return DEFAULT_WIDTH
    for w in ALLOWED_WIDTHS:
        if w >= requested:
            return w
    return ALLOWED_WIDTHS[-1]


def ensure_thumbnail(config: Config, file_id: int, stored_path: str, page: int,
                     width: int) -> Path:
    """Path of the cached WebP for 1-based `page` at `width` (clamped), rendering it if
    needed. Raises IndexError for a page out of range, FileNotFoundError if the PDF is
    missing."""
    width = clamp_width(width)
    dest = storage.thumb_path(config, file_id, page, width)
    if dest.is_file():
        return dest
    src = storage.library_file(config, stored_path)
    if not src.is_file():
        raise FileNotFoundError(src)
    data = pdf.render_page_webp(src, page - 1, width)
    storage.atomic_write_bytes(data, dest)
    return dest
