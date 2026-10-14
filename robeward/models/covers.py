"""Pattern covers: automatic (first page of a chosen file, SPEC §5.4) or uploaded image."""

from __future__ import annotations

import io
import sqlite3
import warnings
from pathlib import Path
from typing import IO

from PIL import Image, ImageOps, UnidentifiedImageError

from robeward import pdf, storage, thumbs
from robeward.config import Config
from robeward.models.common import FileTxn

MAX_COVER_PX = 1200
ACCEPTED_FORMATS = {"JPEG", "PNG", "WEBP"}
MAX_SOURCE_PIXELS = 80_000_000


class InvalidImage(ValueError):
    pass


def auto_cover_file(conn: sqlite3.Connection, pattern) -> sqlite3.Row | None:
    """The file whose first page is the automatic cover: `cover_file_id` if set, else the
    first `instructions` file, else the first file by sort_order."""
    if pattern["cover_file_id"]:
        row = conn.execute("SELECT * FROM pattern_files WHERE id = ? AND pattern_id = ?",
                           (pattern["cover_file_id"], pattern["id"])).fetchone()
        if row:
            return row
    return conn.execute(
        "SELECT * FROM pattern_files WHERE pattern_id = ? "
        "ORDER BY role = 'instructions' DESC, sort_order, id LIMIT 1", (pattern["id"],)).fetchone()


def cover_image_path(conn: sqlite3.Connection, config: Config, pattern) -> Path | None:
    """Path of the cover image to serve: the uploaded cover, or the auto cover rendered
    into the thumbnail cache. None when there is nothing to show (no files)."""
    if pattern["cover_source"] == "upload":
        path = storage.cover_path(config, pattern["id"])
        if path.is_file():
            return path
    row = auto_cover_file(conn, pattern)
    if row is None:
        return None
    try:
        return thumbs.ensure_thumbnail(config, row["id"], row["stored_path"], 1,
                                       thumbs.COVER_WIDTH)
    except (OSError, IndexError, storage.StorageError, pdf.RenderError):
        return None


def process_cover_image(stream: IO[bytes]) -> bytes:
    """Decode a JPEG/PNG/WebP, apply EXIF orientation, fit into 1200×1200 and re-encode
    as WebP. Raises InvalidImage."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            img = Image.open(stream)
            if img.format not in ACCEPTED_FORMATS:
                raise InvalidImage(img.format or "unknown format")
            if img.width * img.height > MAX_SOURCE_PIXELS:
                raise InvalidImage("image too large")
            img.load()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError,
            Image.DecompressionBombWarning) as exc:
        raise InvalidImage(str(exc)) from exc
    img = ImageOps.exif_transpose(img)
    has_alpha = img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info)
    img = img.convert("RGBA" if has_alpha else "RGB")
    img.thumbnail((MAX_COVER_PX, MAX_COVER_PX), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="WEBP", quality=85, method=4)
    return buf.getvalue()


def stage_cover(config: Config, stream: IO[bytes], filename: str) -> str:
    """Process an uploaded cover image and keep it in staging until the form is saved
    (so it survives a validation error). Returns the staging token."""
    data = process_cover_image(stream)
    token, _path, _size, _digest = storage.stage_stream(config, io.BytesIO(data), filename,
                                                        kind="cover")
    return token


def apply_staged_cover(conn: sqlite3.Connection, ft: FileTxn, pattern_id: int,
                       token: str) -> None:
    """Install a staged cover as the pattern's uploaded cover (replacing any previous)."""
    src = storage.staged_file(ft.config, token)
    ft.copy_after.append((src, storage.cover_path(ft.config, pattern_id)))
    ft.staging_after.append(token)
    conn.execute("UPDATE patterns SET cover_source = 'upload' WHERE id = ?", (pattern_id,))


def set_auto_cover(conn: sqlite3.Connection, ft: FileTxn, pattern_id: int,
                   file_id: int | None) -> None:
    """Switch to the automatic cover (optionally from a specific file) and delete any
    uploaded cover image after commit."""
    if file_id is not None and conn.execute(
            "SELECT 1 FROM pattern_files WHERE id = ? AND pattern_id = ?",
            (file_id, pattern_id)).fetchone() is None:
        file_id = None
    conn.execute("UPDATE patterns SET cover_source = 'auto', cover_file_id = ? WHERE id = ?",
                 (file_id, pattern_id))
    uploaded = storage.cover_path(ft.config, pattern_id)
    if uploaded.exists():
        ft.delete_after.append(uploaded)
