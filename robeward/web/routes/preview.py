"""PDF preview page (SPEC §6.3): page thumbnail strip + pdf.js viewer."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from robeward import thumbs
from robeward.models import files as files_model
from robeward.web.deps import DB, Cfg
from robeward.web.pattern_form import file_details
from robeward.web.render import render

router = APIRouter()

THUMB_WIDTH = 160


@router.get("/files/{file_id}/preview")
def preview(file_id: int, request: Request, conn: DB, config: Cfg):
    row = files_model.get_file(conn, file_id, include_deleted=True)
    if row is None:
        raise HTTPException(404)
    w_mm, h_mm = row["page_width_mm"], row["page_height_mm"]
    ratio = (h_mm / w_mm) if w_mm and h_mm else 297 / 210
    thumb_height = max(1, round(THUMB_WIDTH * ratio))
    return render(request, "files/preview.html", {
        "file": row,
        "details": file_details(row["page_count"], w_mm, h_mm, row["size_bytes"]),
        "page_count": row["page_count"] or 1,
        "thumb_width": THUMB_WIDTH,
        "thumb_width_2x": thumbs.clamp_width(THUMB_WIDTH * 2),
        "thumb_height": thumb_height,
        "in_trash": row["pattern_deleted_at"] is not None,
    })
