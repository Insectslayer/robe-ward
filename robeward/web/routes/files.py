"""Stored files: raw download with HTTP Range, page thumbnails, covers and the preview page.

Files of patterns in the trash are still served (raw, thumbnails, cover, preview): the trash page
and the detail page of a trashed pattern show them, and they are only gone once purged. The
preview page says that the pattern is in the trash.
"""

import logging
import re
import unicodedata
from pathlib import Path, PurePosixPath
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse, Response
from PIL import Image

from robeward import covers, filetypes, markdown, storage, thumbs
from robeward.filetypes import FileType
from robeward.models import files as files_model
from robeward.models import patterns
from robeward.web.deps import AppConfig, DbConn
from robeward.web.render import render

log = logging.getLogger(__name__)

router = APIRouter()

PLACEHOLDER_URL = "/static/img/cover-placeholder.svg"
#: Text previews show at most this many bytes (§6.3).
TEXT_PREVIEW_BYTES = 1_000_000
#: Strip thumbnails: CSS width and the 2x width for high-DPI screens (rebuilt by ``thumbs``).
STRIP_WIDTH = 160
STRIP_WIDTH_2X = 320
#: Length of the sha256 prefix used as the cache-busting ``v`` parameter.
VERSION_LEN = 12

#: A versioned URL (``?v=<sha256 prefix>``) never changes content: the file id is never reused
#: with other content without the hash changing.
CACHE_IMMUTABLE = "private, max-age=31536000, immutable"
CACHE_REVALIDATE = "private, no-cache"


def version_of(row) -> str:
    """The ``v`` query value for URLs derived from a file's content."""
    return (row["sha256"] or "")[:VERSION_LEN]


def content_disposition(disposition: str, filename: str) -> str:
    """``inline``/``attachment`` with an ASCII fallback name and the UTF-8 name (RFC 6266/5987)."""
    decomposed = unicodedata.normalize("NFKD", filename)
    ascii_name = "".join(c for c in decomposed if not unicodedata.combining(c))
    ascii_name = re.sub(r'[^\x20-\x7e]|["\\]', "_", ascii_name).strip() or "soubor"
    return (f'{disposition}; filename="{ascii_name}"; '
            f"filename*=UTF-8''{quote(filename, safe='')}")


def download_name(row) -> str:
    """Filename offered for a stored file: the original name (the cover: ``náhled.webp``)."""
    if row["kind"] == "cover":
        return files_model.COVER_ZIP_NAME
    return storage.sanitize_filename(row["original_filename"]
                                     or PurePosixPath(row["stored_path"]).name)


def _load_file(conn, config, file_id: int) -> tuple[dict, Path]:
    """The file row and its path on disk; 404 if either is missing."""
    row = files_model.get_file(conn, file_id)
    if row is None:
        raise HTTPException(404)
    try:
        path = files_model.file_abspath(config, row)
    except ValueError:
        log.warning("file %s has a stored path outside the library", file_id)
        raise HTTPException(404) from None
    if not path.is_file():
        log.warning("file %s is missing on disk: %s", file_id, path)
        raise HTTPException(404, "Soubor chybí v úložišti. Spusťte „robeward check“.")
    return row, path


def _text_charset(path: Path) -> str:
    try:
        return filetypes.detect_text_encoding(path)
    except filetypes.RejectedFile:
        return filetypes.read_text(path)[1]


def _not_modified(request: Request, etag: str) -> bool:
    tags = [t.strip() for t in request.headers.get("if-none-match", "").split(",")]
    return etag in tags or "*" in tags


def _cached_image(request: Request, path: Path, etag: str, versioned: bool) -> Response:
    headers = {"ETag": etag, "Cache-Control": CACHE_IMMUTABLE if versioned else CACHE_REVALIDATE}
    if _not_modified(request, etag):
        return Response(status_code=304, headers=headers)
    return FileResponse(path, media_type="image/webp", headers=headers)


# --- raw file -----------------------------------------------------------------------------------


@router.get("/files/{file_id}/raw")
def raw(file_id: int, conn: DbConn, config: AppConfig, download: bool = False):
    """The stored file, inline (``?download=1``: as an attachment); supports HTTP Range."""
    row, path = _load_file(conn, config, file_id)
    file_type = files_model.file_type(row)
    if filetypes.is_text(file_type):
        # Markdown too: browsers show text/plain inline but offer text/markdown as a download.
        media_type = f"text/plain; charset={_text_charset(path)}"
    else:
        media_type = filetypes.MEDIA_TYPES.get(file_type, "application/octet-stream")
    headers = {
        "Content-Disposition": content_disposition("attachment" if download else "inline",
                                                   download_name(row)),
        "Cache-Control": CACHE_REVALIDATE,
    }
    return FileResponse(path, media_type=media_type, headers=headers)


# --- thumbnails and covers ----------------------------------------------------------------------


@router.get("/files/{file_id}/pages/{page:int}.webp")
def page_thumbnail(file_id: int, page: int, request: Request, conn: DbConn, config: AppConfig,
                   w: int | None = None, v: str | None = None):
    """WebP thumbnail of a PDF page or an image (page 1); ``w`` is clamped to ``thumbs.WIDTHS``.

    ``v`` (the sha256 prefix, set by pages) only makes the URL change with the content; a
    matching ``v`` makes the response cacheable for good.
    """
    row = files_model.get_file(conn, file_id)
    if row is None:
        raise HTTPException(404)
    width = thumbs.clamp_width(w)
    path = thumbs.thumbnail_path(config, row, page, width)
    if path is None:
        raise HTTPException(404)
    version = version_of(row)
    etag = f'"{version or file_id}-p{page}-w{width}"'
    return _cached_image(request, path, etag, bool(version) and v == version)


@router.get("/patterns/{pattern_id}/cover.webp")
def cover(pattern_id: int, request: Request, conn: DbConn, config: AppConfig,
          w: int | None = None, v: str | None = None):
    """The pattern's cover (resized when ``w`` is given), or a redirect to the placeholder."""
    if patterns.get(conn, pattern_id, include_deleted=True) is None:
        raise HTTPException(404)
    row = covers.get_cover(conn, pattern_id)
    path = None
    if row is not None:
        if w is None:
            try:
                path = files_model.file_abspath(config, row)
            except ValueError:
                path = None
            if path is not None and not path.is_file():
                path = None
        else:
            path = thumbs.thumbnail_path(config, row, 1, w)
    if row is None or path is None:
        return RedirectResponse(PLACEHOLDER_URL, status_code=302,
                                headers={"Cache-Control": CACHE_REVALIDATE})
    version = version_of(row)
    width = "full" if w is None else thumbs.clamp_width(w)
    etag = f'"{version or row["id"]}-cover-w{width}"'
    return _cached_image(request, path, etag, bool(version) and v == version)


# --- preview page (§6.3) ------------------------------------------------------------------------


def _image_size(path: Path) -> tuple[int, int] | None:
    try:
        with Image.open(path) as im:
            return im.size
    except (OSError, ValueError, Image.DecompressionBombError):
        return None


@router.get("/files/{file_id}/preview")
def preview(file_id: int, request: Request, conn: DbConn, config: AppConfig,
            source: bool = False):
    """One preview page for every file type: PDF viewer, image or text (``?source=1``: the raw
    Markdown source)."""
    row, path = _load_file(conn, config, file_id)
    file = files_model.enrich(row)
    file_type = files_model.file_type(row)
    ctx = {
        "file": file,
        "pattern_id": row["pattern_id"],
        "pattern_name": row["pattern_name"],
        "in_trash": row["pattern_deleted_at"] is not None,
        "type_label": filetypes.TYPE_LABELS.get(file_type, "") if file_type else "",
        "v": version_of(row),
        "strip_width": STRIP_WIDTH,
        "strip_width_2x": STRIP_WIDTH_2X,
    }
    if file["is_pdf"]:
        width, height = row["page_width_mm"], row["page_height_mm"]
        ctx["strip_height"] = (round(STRIP_WIDTH * height / width)
                               if width and height else round(STRIP_WIDTH * 297 / 210))
        ctx["pages"] = range(1, (row["page_count"] or 1) + 1)
    elif file["is_image"]:
        ctx["image_size"] = _image_size(path)
    elif file["is_text"]:
        text, encoding, truncated = filetypes.read_text(path, TEXT_PREVIEW_BYTES)
        is_md = file_type == FileType.MD
        ctx.update(
            text=text,
            encoding="UTF-8" if encoding == "utf-8" else "Windows-1250",
            truncated=truncated,
            limit_bytes=TEXT_PREVIEW_BYTES,
            is_md=is_md,
            show_source=source or not is_md,
            rendered=markdown.render(text) if is_md and not source else None,
        )
    return render(request, "files/preview.html", ctx)
