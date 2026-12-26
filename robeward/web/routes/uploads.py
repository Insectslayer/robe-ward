"""Uploads to the staging area (SPEC §6.4, §6.5): ``POST /uploads`` and their thumbnails."""

import sqlite3
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import JSONResponse, Response

from robeward import filetypes, staging, thumbs
from robeward.config import Config
from robeward.web.deps import AppConfig, get_config, get_db

router = APIRouter()


@router.post("/uploads")
def upload(
    file: Annotated[UploadFile, File()],
    conn: Annotated[sqlite3.Connection, Depends(get_db)],
    config: Annotated[Config, Depends(get_config)],
    rel_path: Annotated[str | None, Form()] = None,
) -> JSONResponse:
    """Stage one uploaded file (or archive) and return the inspected files as JSON.

    Response: ``{"upload_id", "files": [StagedFile...], "skipped": [{"name", "reason"}],
    "error": null | "<Czech message>"}``; status 422 when the file was rejected.
    """
    result = staging.save_upload(config, conn, file.file, file.filename or "soubor", rel_path)
    return JSONResponse(result.as_dict(), status_code=422 if result.error else 200)


@router.get("/uploads/{staged_id}/thumb.webp")
def staged_thumbnail(staged_id: str, config: AppConfig, w: int | None = None) -> Response:
    """Page 1 of a staged PDF or image for the form's file list. Rendered on every request (the
    browser caches it): a staged id never changes content and is gone after the save."""
    item = staging.get_staged(config, staged_id)
    if item is None or item.type not in filetypes.COVER_SOURCE_TYPES or not item.path.is_file():
        raise HTTPException(404)
    data = thumbs.render(item.path, item.type, 1, thumbs.clamp_width(w))
    if data is None:
        raise HTTPException(404)
    return Response(data, media_type="image/webp",
                    headers={"Cache-Control": "private, max-age=86400, immutable"})
