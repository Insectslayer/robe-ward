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
    missing, pdf.RenderError if it can't be rendered."""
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


# --- cache maintenance (`robeward thumbs`) -------------------------------------------------

# Widths the UI requests: the preview strip at 1x/2x and the auto cover.
PREVIEW_WIDTHS = (160, 320)


def cache_stats(config: Config) -> tuple[int, int]:
    """(number of cached thumbnails, total bytes)."""
    root = config.cache_path / "thumbs"
    count = size = 0
    if root.is_dir():
        for path in root.rglob("*.webp"):
            if path.is_file():
                count += 1
                size += path.stat().st_size
    return count, size


def clear_cache(config: Config) -> None:
    import shutil

    shutil.rmtree(config.cache_path / "thumbs", ignore_errors=True)


def rebuild(conn, config: Config, progress=None) -> tuple[int, int]:
    """Clear the thumbnail cache and render the thumbnails the UI uses: every page of every
    file at the preview strip widths, and page 1 at the cover width. Returns
    (thumbnails rendered, files that failed). `progress(row)` is called per file."""
    clear_cache(config)
    rendered = failed = 0
    rows = conn.execute("SELECT id, stored_path, page_count FROM pattern_files ORDER BY id")
    for row in rows.fetchall():
        if progress:
            progress(row)
        jobs = [(page, w) for page in range(1, (row["page_count"] or 1) + 1)
                for w in PREVIEW_WIDTHS]
        jobs.append((1, COVER_WIDTH))
        try:
            for page, width in jobs:
                ensure_thumbnail(config, row["id"], row["stored_path"], page, width)
                rendered += 1
        except Exception:  # a damaged PDF must not stop the rebuild
            log.warning("Could not render thumbnails of file %s", row["id"], exc_info=True)
            failed += 1
    return rendered, failed
