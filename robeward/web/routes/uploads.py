"""Uploads to the staging area (SPEC §6.4, §6.5): ``POST /uploads``."""

import sqlite3
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, UploadFile
from fastapi.responses import JSONResponse

from robeward import staging
from robeward.config import Config
from robeward.web.deps import get_config, get_db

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
