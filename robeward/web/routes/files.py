"""Uploads to staging, PDF streaming, page thumbnails and cover images."""

from __future__ import annotations

import logging
import re
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from starlette.datastructures import FormData, UploadFile

from robeward import pdf, storage, thumbs
from robeward.i18n import _
from robeward.models import covers
from robeward.models import files as files_model
from robeward.models import patterns as patterns_model
from robeward.web.app import STATIC_DIR
from robeward.web.deps import DB, Cfg
from robeward.web.pattern_form import staged_file_json

log = logging.getLogger(__name__)
router = APIRouter()

PLACEHOLDER_COVER = STATIC_DIR / "img" / "cover-placeholder.svg"
MAX_FILES_PER_UPLOAD = 50


def content_disposition(kind: str, filename: str) -> str:
    """`inline|attachment; filename="<ASCII fallback>"; filename*=UTF-8''<RFC 5987>`."""
    filename = re.sub(r"[\x00-\x1f\x7f]", "", filename) or "file.pdf"
    fallback = filename.encode("ascii", "ignore").decode("ascii")
    fallback = re.sub(r'["\\;]', "_", fallback).strip() or "file.pdf"
    if fallback.startswith("."):
        fallback = "file" + fallback
    return f"{kind}; filename=\"{fallback}\"; filename*=UTF-8''{quote(filename, safe='')}"


# --- uploads ---------------------------------------------------------------------------------

async def get_upload_form(request: Request) -> FormData:
    config = request.app.state.config
    limit = config.max_upload_mb * 1024 * 1024
    length = request.headers.get("content-length")
    if length and length.isdigit() and int(length) > limit * MAX_FILES_PER_UPLOAD:
        raise HTTPException(413)
    return await request.form(max_files=MAX_FILES_PER_UPLOAD, max_fields=20)


@router.post("/uploads")
def upload_files(form: Annotated[FormData, Depends(get_upload_form)], conn: DB, config: Cfg):
    """Stage uploaded PDFs ("file" fields). Returns JSON:
    {"files": [<staged file, see pattern_form.staged_file_json>],
     "errors": [{"filename", "error"}]}; status 422 if nothing could be staged."""
    staged, errors = [], []
    uploads = [u for u in form.getlist("file") if isinstance(u, UploadFile)]
    for upload in uploads:
        name = upload.filename or "file.pdf"
        try:
            meta = files_model.stage_pdf(config, upload.file, name)
        except storage.UploadTooLarge:
            errors.append({"filename": name, "error": _(
                "The file is larger than %(max)s MB.") % {"max": config.max_upload_mb}})
            continue
        except pdf.InvalidPdf:
            errors.append({"filename": name, "error": _(
                "This is not a PDF file, or it can't be opened.")})
            continue
        staged.append(staged_file_json(conn, meta))
    if not uploads:
        errors.append({"filename": "", "error": _("No file was uploaded.")})
    return JSONResponse({"files": staged, "errors": errors},
                        status_code=200 if staged else 422)


# --- files -----------------------------------------------------------------------------------

def _file_or_404(conn, file_id: int):
    # Trashed patterns' files stay available (e.g. for a trash page preview).
    row = files_model.get_file(conn, file_id, include_deleted=True)
    if row is None:
        raise HTTPException(404)
    return row


@router.get("/files/{file_id}/raw")
def raw_file(file_id: int, conn: DB, config: Cfg, download: bool = False):
    row = _file_or_404(conn, file_id)
    path = files_model.file_path(config, row)
    if not path.is_file():
        raise HTTPException(404)
    disposition = content_disposition("attachment" if download else "inline",
                                      row["original_filename"])
    return FileResponse(path, media_type="application/pdf",
                        headers={"content-disposition": disposition,
                                 "cache-control": "private, max-age=3600"})


@router.get("/files/{file_id}/pages/{page}.webp")
def page_thumbnail(file_id: int, page: int, conn: DB, config: Cfg,
                   w: int = thumbs.DEFAULT_WIDTH):
    row = _file_or_404(conn, file_id)
    if not 1 <= page <= row["page_count"]:
        raise HTTPException(404)
    try:
        path = thumbs.ensure_thumbnail(config, file_id, row["stored_path"], page, w)
    except (IndexError, FileNotFoundError, storage.StorageError):
        raise HTTPException(404) from None
    except pdf.RenderError:
        log.warning("Could not render page %s of file %s", page, file_id, exc_info=True)
        raise HTTPException(404) from None
    # A file id's content never changes, so thumbnails can be cached for long.
    return FileResponse(path, media_type="image/webp",
                        headers={"cache-control": "private, max-age=604800, immutable"})


@router.get("/patterns/{pattern_id}/cover.webp")
def cover_image(pattern_id: int, conn: DB, config: Cfg):
    pattern = patterns_model.get_pattern(conn, pattern_id, include_deleted=True)
    if pattern is None:
        raise HTTPException(404)
    path = covers.cover_image_path(conn, config, pattern)
    if path is None:
        return FileResponse(PLACEHOLDER_COVER, media_type="image/svg+xml",
                            headers={"cache-control": "no-cache"})
    return FileResponse(path, media_type="image/webp", headers={"cache-control": "no-cache"})
