"""Pattern add/detail/edit pages, favorite toggle and moving to the trash."""

from __future__ import annotations

import logging
import sqlite3
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from starlette.datastructures import FormData, UploadFile

from robeward import sizes, storage
from robeward.config import Config
from robeward.i18n import _
from robeward.models import ConflictError, NotFound, ValidationError, covers
from robeward.models import files as files_model
from robeward.models import patterns as patterns_model
from robeward.models import tags as tags_model
from robeward.models.editor import save_pattern
from robeward.web import flash, pattern_form
from robeward.web.deps import DB, Cfg, limit_body
from robeward.web.render import is_htmx, render
from robeward.web.routes.core import safe_next

log = logging.getLogger(__name__)
router = APIRouter()

MAX_FORM_FIELDS = 5000


async def get_form(request: Request) -> FormData:
    """Parsed (multipart or urlencoded) form; async so sync routes can use it. The body
    (fields plus a cover image) is limited to the upload size limit."""
    limit = request.app.state.config.max_upload_mb * 1024 * 1024
    return await limit_body(request, limit).form(max_fields=MAX_FORM_FIELDS, max_files=5)


FormDep = Annotated[FormData, Depends(get_form)]


def _pattern_or_404(conn: sqlite3.Connection, pattern_id: int, include_deleted: bool = False):
    row = patterns_model.get_pattern(conn, pattern_id, include_deleted=include_deleted)
    if row is None:
        raise HTTPException(404)
    return row


def local_referer(request: Request, default: str) -> str:
    """The Referer as a local path if it points at this app, else `default`."""
    ref = urlsplit(request.headers.get("referer", ""))
    if ref.netloc and ref.netloc.lower() == request.headers.get("host", "").lower():
        return safe_next(ref.path + (f"?{ref.query}" if ref.query else ""), default)
    return default


def cover_url(pattern) -> str:
    return f"/patterns/{pattern['id']}/cover.webp?v={pattern['updated_at']}"


# --- add / edit ----------------------------------------------------------------------------

def _render_form(request: Request, conn, config, state, errors=None, pattern=None,
                 status_code: int = 200, conflict: bool = False):
    ctx = pattern_form.template_context(conn, config, state, errors, pattern)
    ctx["conflict"] = conflict
    return render(request, "patterns/form.html", ctx, status_code=status_code)


def _stage_cover_upload(config: Config, form: FormData, state, errors: dict) -> None:
    upload = form.get("cover_image")
    if not isinstance(upload, UploadFile) or not upload.filename:
        return
    try:
        state.cover_upload_id = covers.stage_cover(config, upload.file, upload.filename)
        state.cover_source = "upload"
    except covers.InvalidImage:
        errors["cover_image"] = _("The image could not be read. Use a JPEG, PNG or WebP file.")
    except storage.UploadTooLarge:
        errors["cover_image"] = _("The image is too large.")


def _submit(request: Request, conn, config, form: FormData, pattern=None):
    state = pattern_form.state_from_form(conn, form)
    upload_errors: dict[str, str] = {}
    _stage_cover_upload(config, form, state, upload_errors)
    changes, errors = pattern_form.validate(conn, config, state,
                                            pattern["id"] if pattern is not None else None)
    errors.update(upload_errors)
    if errors:
        return _render_form(request, conn, config, state, errors, pattern, status_code=422)
    try:
        pattern_id = save_pattern(conn, config, changes,
                                  pattern_id=pattern["id"] if pattern is not None else None,
                                  expected_updated_at=state.updated_at if pattern is not None
                                  else None)
    except ConflictError:
        return _render_form(request, conn, config, state, {}, pattern, status_code=409,
                            conflict=True)
    except ValidationError as exc:
        field = exc.field or "form"
        return _render_form(request, conn, config, state, {field: exc.message}, pattern,
                            status_code=422)
    except storage.StorageError:
        return _render_form(request, conn, config, state, {
            "files": _("An uploaded file has expired. Please upload it again.")}, pattern,
            status_code=422)
    url = f"/patterns/{pattern_id}"
    if is_htmx(request):
        return RedirectResponse(url, status_code=303, headers={"HX-Redirect": url})
    return RedirectResponse(url, status_code=303)


@router.get("/patterns/new")
def new_pattern(request: Request, conn: DB, config: Cfg):
    return _render_form(request, conn, config, pattern_form.empty_state(config))


@router.post("/patterns")
def create_pattern(request: Request, form: FormDep, conn: DB, config: Cfg):
    return _submit(request, conn, config, form)


@router.get("/patterns/{pattern_id}/edit")
def edit_pattern(pattern_id: int, request: Request, conn: DB,
                 config: Cfg):
    pattern = _pattern_or_404(conn, pattern_id)
    return _render_form(request, conn, config, pattern_form.state_from_pattern(conn, pattern),
                        pattern=pattern)


@router.post("/patterns/{pattern_id}")
def update_pattern(pattern_id: int, request: Request, form: FormDep, conn: DB, config: Cfg):
    pattern = _pattern_or_404(conn, pattern_id)
    return _submit(request, conn, config, form, pattern)


# --- detail ----------------------------------------------------------------------------------

def detail_context(conn: sqlite3.Connection, pattern) -> dict:
    pid = pattern["id"]
    groups = sizes.sizes_by_system(conn, [pid])[pid]
    files = []
    for r in files_model.list_files(conn, pid):
        files.append({"row": r, "details": pattern_form.file_details(
            r["page_count"], r["page_width_mm"], r["page_height_mm"], r["size_bytes"])})
    return {
        "pattern": pattern,
        "tags": tags_model.pattern_tags(conn, pid),
        "size_groups": [{"system": g["system"], "text": text}
                        for g, text in zip(groups, sizes.summary_parts(groups), strict=True)],
        "chart": sizes.chart_table(conn, pid),
        "files": files,
        "cover_url": cover_url(pattern),
    }


@router.get("/patterns/{pattern_id}")
def pattern_detail(pattern_id: int, request: Request, conn: DB):
    pattern = _pattern_or_404(conn, pattern_id)
    return render(request, "patterns/detail.html", detail_context(conn, pattern))


# --- favorite & trash ------------------------------------------------------------------------

@router.post("/patterns/{pattern_id}/favorite")
def toggle_favorite(pattern_id: int, request: Request, conn: DB):
    try:
        patterns_model.set_favorite(conn, pattern_id)
    except NotFound:
        raise HTTPException(404) from None
    pattern = _pattern_or_404(conn, pattern_id)
    if is_htmx(request):
        return render(request, "partials/favorite_button.html", {"pattern": pattern})
    return RedirectResponse(local_referer(request, f"/patterns/{pattern_id}"), status_code=303)


@router.post("/patterns/{pattern_id}/delete")
def delete_pattern(pattern_id: int, request: Request, conn: DB):
    try:
        patterns_model.trash_pattern(conn, pattern_id)
    except NotFound:
        raise HTTPException(404) from None
    headers = {"HX-Redirect": "/"} if is_htmx(request) else None
    resp = RedirectResponse("/", status_code=303, headers=headers)
    flash.set_flash(resp, "trashed", pattern_id)  # "Deleted — Undo"
    return resp

