"""Trash page, restore and permanent deletion (SPEC §6.8). Moving a pattern to the
trash is `POST /patterns/{id}/delete` in routes.patterns."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from robeward.models import NotFound
from robeward.models import patterns as patterns_model
from robeward.web import flash
from robeward.web.deps import DB, Cfg
from robeward.web.render import is_htmx, render
from robeward.web.routes.core import safe_next

router = APIRouter()


def _redirect(request: Request, url: str, flash_key: str, pattern_id: int | None = None):
    headers = {"HX-Redirect": url} if is_htmx(request) else None
    resp = RedirectResponse(url, status_code=303, headers=headers)
    flash.set_flash(resp, flash_key, pattern_id)
    return resp


@router.get("/trash")
def trash(request: Request, conn: DB):
    return render(request, "trash.html",
                  {"patterns": patterns_model.list_patterns(conn, deleted=True)})


@router.post("/patterns/{pattern_id}/restore")
def restore(pattern_id: int, request: Request, conn: DB,
            next: Annotated[str, Form()] = "/trash"):
    row = patterns_model.get_pattern(conn, pattern_id, include_deleted=True)
    if row is None:
        raise HTTPException(404)
    if row["deleted_at"] is not None:
        try:
            patterns_model.restore_pattern(conn, pattern_id)
        except NotFound:
            raise HTTPException(404) from None
    return _redirect(request, safe_next(next, "/trash"), "restored")


@router.post("/patterns/{pattern_id}/purge")
def purge(pattern_id: int, request: Request, conn: DB, config: Cfg):
    row = patterns_model.get_pattern(conn, pattern_id, include_deleted=True)
    if row is None or row["deleted_at"] is None:  # only patterns in the trash
        raise HTTPException(404)
    try:
        patterns_model.purge_pattern(conn, config, pattern_id)
    except NotFound:
        raise HTTPException(404) from None
    return _redirect(request, "/trash", "purged")


@router.post("/trash/empty")
def empty_trash(request: Request, conn: DB, config: Cfg):
    patterns_model.purge_trash(conn, config)
    return _redirect(request, "/trash", "emptied")
