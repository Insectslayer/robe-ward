"""Page thumbnails, rendered lazily into ``cache/thumbs/<file_id>/p<page>-<width>.webp``.

PDFs are rendered with ``pdf.render_page`` (pixel count capped for A0 pages); images have only
page 1. Text files have no thumbnails. The cover is page 1 of the file marked as the cover (SPEC
§5.6). The cache is safe to delete.
"""

import io
import logging
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps

from robeward import filetypes, pdf, storage
from robeward.config import Config
from robeward.filetypes import RejectedFile

log = logging.getLogger(__name__)

#: Rendered widths; requests are clamped to the nearest allowed width (≥ requested if possible).
WIDTHS = (160, 320, 640, 1200)
#: The tallest thumbnail relative to its width (very long images are scaled down further).
MAX_ASPECT = 4
THUMB_MAX_PIXELS = 2_000_000
WEBP_QUALITY = 80


def clamp_width(width: int | None) -> int:
    """The smallest allowed width ≥ ``width``, else the largest one."""
    if not width or width <= 0:
        return WIDTHS[1]
    return next((w for w in WIDTHS if w >= width), WIDTHS[-1])


def thumbs_dir(config: Config, file_id: int) -> Path:
    return config.thumbs_dir / str(int(file_id))


def thumbnail_path(config: Config, file_row: Mapping[str, Any], page: int = 1,
                   width: int | None = None) -> Path | None:
    """Path of the WebP thumbnail of ``page`` (1-based) at a clamped ``width``, rendered on demand.

    ``file_row`` needs ``id`` and ``stored_path`` (a ``pattern_files`` row). Returns ``None`` when
    there is no such thumbnail: text files, pages that don't exist, unreadable files.
    """
    width = clamp_width(width)
    file_type = filetypes.type_for_path(file_row["stored_path"])
    if page < 1 or file_type is None or filetypes.is_text(file_type):
        return None
    if filetypes.is_image(file_type) and page != 1:
        return None
    target = thumbs_dir(config, file_row["id"]) / f"p{page}-{width}.webp"
    if target.exists():
        return target
    source = config.library_dir / file_row["stored_path"]
    if not storage.is_within(source, config.library_dir) or not source.is_file():
        return None
    data = render(source, file_type, page, width)
    if data is None:
        return None
    storage.atomic_write_bytes(data, target)
    return target


def render(source: Path, file_type: str, page: int, width: int) -> bytes | None:
    """WebP bytes of ``page`` (1-based) of a PDF or image, or ``None`` if it can't be rendered."""
    try:
        image = (pdf.render_page(source, page - 1, width, THUMB_MAX_PIXELS)
                 if file_type == filetypes.FileType.PDF else _load_image(source))
        image.thumbnail((width, width * MAX_ASPECT))
        buf = io.BytesIO()
        image.save(buf, "WEBP", quality=WEBP_QUALITY)
    except IndexError:
        return None
    except (RejectedFile, OSError, ValueError, Image.DecompressionBombError) as exc:
        log.warning("cannot render page %s of %s: %s", page, source.name, exc)
        return None
    return buf.getvalue()


def _load_image(path: Path) -> Image.Image:
    with Image.open(path) as im:
        im.draft("RGB", (WIDTHS[-1], WIDTHS[-1]))  # JPEG: decode at a reduced scale
        image = ImageOps.exif_transpose(im)
        return image.convert("RGBA" if image.mode in ("RGBA", "LA", "P") else "RGB")


def delete_for_file(config: Config, file_id: int) -> None:
    """Remove the cached thumbnails of a file."""
    storage.remove_tree(thumbs_dir(config, file_id))


def cache_size(config: Config) -> int:
    """Total size of the thumbnail cache in bytes."""
    if not config.thumbs_dir.exists():
        return 0
    return sum(p.stat().st_size for p in config.thumbs_dir.rglob("*") if p.is_file())
