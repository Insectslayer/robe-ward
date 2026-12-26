"""Bulk import (SPEC §6.5): ``GET /import``, ``POST /import/proposal`` and ``POST /import``.

The page keeps only UI state and the upload queue; the rows are computed here by ``importer``
from the picked paths, the upload results and the user's edits, and each row is committed with
its own ``POST /import`` request.
"""

from typing import Annotated, Any

from fastapi import APIRouter, Body, Request
from fastapi.responses import HTMLResponse, JSONResponse

from robeward import bulk_import, filetypes, importer
from robeward.models import tags as tags_model
from robeward.web.deps import AppConfig, DbConn
from robeward.web.render import render

router = APIRouter()

_COMMIT_STATUS = {
    bulk_import.IMPORTED: 200,
    bulk_import.ALREADY_IMPORTED: 200,
    bulk_import.MISSING_UPLOADS: 409,
    bulk_import.INVALID: 422,
}


@router.get("/import", response_class=HTMLResponse)
def import_page(request: Request, conn: DbConn) -> HTMLResponse:
    tags = {kind: tags_model.list_tags(conn, kind) for kind in importer.TAG_KINDS}
    kind_labels = {k: filetypes.KIND_LABELS[k] for k in filetypes.FILE_KINDS}
    return render(request, "import/page.html", {
        "section": "import",
        "tag_kinds": importer.TAG_KINDS,
        "tag_options": {kind: [t["name"] for t in items] for kind, items in tags.items()},
        "tag_colors": {kind: {t["name"]: t["color"] for t in items if t["color"]}
                       for kind, items in tags.items()},
        "kind_labels": kind_labels,
    })


@router.post("/import/proposal")
def proposal(
    conn: DbConn,
    config: AppConfig,
    body: Annotated[dict[str, Any], Body()],
) -> JSONResponse:
    """The import tree and its rows (SPEC §6.5).

    Request: ``{"files": [{"path", "size", "upload_id"?, "error"?}], "state": ImportState,
    "switch": {"path", "mode"?} | null}`` — the picked files in pick order (with the upload id
    once uploaded, or the rejection message), the user's edits, and optionally a node switch
    to apply (the server clears the merges and split-outs in its subtree).

    Response: ``{"items": [node | row], "upload": [paths], "expired": [paths], "skipped":
    [{"path", "reason"}], "counts": {status: n}, "state": ImportState, "cleared": n}``.
    """
    picked = [f for f in body.get("files") or [] if isinstance(f, dict)]
    state = importer.ImportState.from_json(body.get("state"))
    sources, expired = bulk_import.load_sources(conn, config, picked)
    tree = importer.group_files(sources)
    cleared = 0
    switch = body.get("switch")
    if isinstance(switch, dict) and isinstance(switch.get("path"), str):
        mode = switch.get("mode") if switch.get("mode") in importer.MODES else None
        state, cleared = importer.switch_mode(tree, state, switch["path"], mode)
    data = importer.propose(tree, state).as_dict()
    data["expired"] = expired
    data["cleared"] = cleared
    return JSONResponse(data)


@router.post("/import")
def commit(
    conn: DbConn,
    config: AppConfig,
    body: Annotated[dict[str, Any], Body()],
) -> JSONResponse:
    """Commit one row: ``{"key", "name", "tags": {kind: [names]}, "files": [{"staged_id",
    "kind"}], "cover": {"staged_id"} | null}`` (the row's ``commit`` from the proposal).

    200 ``imported`` / ``already_imported`` with ``pattern_id`` and ``url``,
    409 ``missing_uploads`` with the ``missing`` staged ids, 422 ``invalid``
    with field ``errors``.
    """
    result = bulk_import.commit_row(conn, config, body)
    data = result.as_dict()
    data["key"] = body.get("key") if isinstance(body.get("key"), str) else None
    return JSONResponse(data, status_code=_COMMIT_STATUS[result.status])
