"""Bulk import page (SPEC §6.5): the page, the grouping proposal and the commit.

Flow (driven by static/js/import.js):

1. The browser lists the chosen/dropped files with their relative paths and asks
   `POST /import/proposal` which of them will be imported (the others are reported as
   skipped).
2. It uploads those one by one to `POST /uploads` (staging).
3. It sends the paths with their upload ids to `POST /import/proposal` again and gets
   the proposed patterns (grouping in `importer.group_files`, one implementation for
   the UI and the CLI) for the review table.
4. It commits rows with `POST /import`, one row per request, so every pattern is saved
   in its own transaction and a failing row doesn't affect the others.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse

from robeward import importer, storage, vocab
from robeward.bulk_import import MAX_DESIGNER_LEN, MAX_NAME_LEN, ImportRow, import_row
from robeward.config import Config
from robeward.i18n import N_, _
from robeward.models import ValidationError
from robeward.models import files as files_model
from robeward.models import patterns as patterns_model
from robeward.models import tags as tags_model
from robeward.models.editor import FileEntry
from robeward.web.deps import DB, Cfg
from robeward.web.pattern_form import staged_file_json
from robeward.web.render import render

log = logging.getLogger(__name__)
router = APIRouter()

MAX_BODY_BYTES = 5 * 1024 * 1024
MAX_PROPOSAL_FILES = 5000
MAX_ROW_FILES = 200
MAX_TAGS_PER_KIND = 100
_TOKEN = re.compile(r"[A-Za-z0-9_-]{16,64}")

SKIP_REASONS = {
    importer.SKIP_NOT_PDF: N_("Not a PDF file"),
    importer.SKIP_HIDDEN: N_("Hidden or system file"),
}


async def get_json_body(request: Request) -> Any:
    """Parsed JSON request body (async so the routes can stay sync)."""
    length = request.headers.get("content-length")
    if length and length.isdigit() and int(length) > MAX_BODY_BYTES:
        raise HTTPException(413)
    body = await request.body()
    if len(body) > MAX_BODY_BYTES:
        raise HTTPException(413)
    try:
        return json.loads(body)
    except ValueError:
        raise HTTPException(400, "invalid JSON") from None


JsonBody = Annotated[Any, Depends(get_json_body)]


def _str(value: Any, limit: int = 1000) -> str:
    return value[:limit] if isinstance(value, str) else ""


@router.get("/import")
def import_page(request: Request, conn: DB, config: Cfg):
    page_data = {
        "roles": [{"value": r, "label": vocab.display_name("file_role", r, None)}
                  for r in files_model.ROLES],
    }
    return render(request, "import.html", {
        "page_data": page_data,
        "designers": patterns_model.designers(conn, limit=500),
    })


# --- proposal --------------------------------------------------------------------------------

def _proposal(conn: sqlite3.Connection, config: Config, entries: list[dict],
              earlier: dict[str, str]) -> dict:
    sources: list[importer.SourceFile] = []
    skipped: list[dict] = []
    importable: list[int] = []
    missing: list[dict] = []
    staged: dict[str, dict] = {}
    for i, entry in enumerate(entries):
        path, root = _str(entry.get("path")), _str(entry.get("root"), 200)
        parts = importer.split_path(path)
        if not parts:
            continue
        reason = importer.skip_reason(parts)
        if reason:
            skipped.append({"index": i, "path": "/".join(parts),
                            "reason": _(SKIP_REASONS[reason])})
            continue
        upload_id = _str(entry.get("upload_id"), 100)
        if not upload_id:
            importable.append(i)
            continue
        try:
            meta = files_model.staged_pdf_info(config, upload_id)
        except storage.StorageError:
            missing.append({"index": i, "path": "/".join(parts)})
            continue
        staged[upload_id] = meta
        sources.append(importer.SourceFile(
            path=path, ref=upload_id, sha256=meta.get("sha256"), root=root,
            page_width_mm=meta.get("page_width_mm"), page_height_mm=meta.get("page_height_mm")))

    proposal = importer.group_files(sources, lambda sha: files_model.find_duplicates(conn, sha),
                                    earlier)
    rows = []
    for n, pattern in enumerate(proposal.patterns):
        row_files = []
        for f in pattern.files:
            info = staged_file_json(conn, staged[f.ref])
            info.update(path=f.path, role=f.role, included=not f.excluded,
                        duplicates=[{"pattern_id": d["pattern_id"],
                                     "pattern_name": d["pattern_name"],
                                     "in_trash": bool(d["in_trash"])}
                                    for d in f.library_duplicates],
                        batch_duplicate_of=f.batch_duplicate_of)
            row_files.append(info)
        rows.append({"key": f"row{n}", "name": pattern.name, "folder": pattern.folder,
                     "included": not pattern.excluded, "files": row_files})
    return {"rows": rows, "skipped": skipped, "importable": importable, "missing": missing}


@router.post("/import/proposal")
def import_proposal(body: JsonBody, conn: DB, config: Cfg):
    """Body: {"files": [{"path", "root", "upload_id"?}], "known": [{"sha256", "path"}]?}
    where `known` lists files of earlier batches still in the review table. Returns
    {"importable": [indices of entries without upload_id that should be uploaded],
     "skipped": [{"index", "path", "reason"}], "missing": [{"index", "path"}] (expired
     uploads), "rows": [proposed pattern, see `_proposal`]}."""
    entries = body.get("files") if isinstance(body, dict) else None
    if not isinstance(entries, list) or len(entries) > MAX_PROPOSAL_FILES:
        return JSONResponse({"error": "invalid request"}, status_code=400)
    entries = [e if isinstance(e, dict) else {} for e in entries]
    known = body.get("known")
    earlier = {}
    for k in known[:MAX_PROPOSAL_FILES] if isinstance(known, list) else []:
        if isinstance(k, dict) and _str(k.get("sha256"), 64):
            earlier.setdefault(_str(k.get("sha256"), 64), _str(k.get("path")))
    return JSONResponse(_proposal(conn, config, entries, earlier))


# --- commit ----------------------------------------------------------------------------------

def _parse_row(config: Config, raw: Any) -> ImportRow:
    """Validate one submitted row; raises ValidationError with a translated message."""
    if not isinstance(raw, dict):
        raise ValidationError(_("This row is invalid."))
    name = " ".join(_str(raw.get("name"), 10_000).split())
    if not name:
        raise ValidationError(_("Enter a name."), field="name")
    if len(name) > MAX_NAME_LEN:
        raise ValidationError(_("The name is too long (at most %(max)s characters).")
                              % {"max": MAX_NAME_LEN}, field="name")
    designer = " ".join(_str(raw.get("designer"), 10_000).split())
    if len(designer) > MAX_DESIGNER_LEN:
        raise ValidationError(_("The designer is too long (at most %(max)s characters).")
                              % {"max": MAX_DESIGNER_LEN}, field="designer")
    tag_refs: dict[str, list[int | str]] = {}
    raw_tags = raw.get("tags") if isinstance(raw.get("tags"), dict) else {}
    for kind in tags_model.KINDS:
        values = raw_tags.get(kind) or []
        refs: list[int | str] = []
        for value in values[:MAX_TAGS_PER_KIND] if isinstance(values, list) else []:
            prefix, _sep, rest = _str(value).partition(":")
            if prefix == "id" and rest.isdecimal() and len(rest) < 19:
                refs.append(int(rest))
            elif prefix == "new" and " ".join(rest.split()):
                tag_name = " ".join(rest.split())
                if len(tag_name) > tags_model.MAX_TAG_LEN:
                    raise ValidationError(_("A tag name is too long."), field="tags")
                refs.append(tag_name)
        tag_refs[kind] = refs
    entries: list[FileEntry] = []
    raw_files = raw.get("files")
    for f in raw_files[:MAX_ROW_FILES] if isinstance(raw_files, list) else []:
        if not isinstance(f, dict):
            continue
        token = _str(f.get("upload_id"), 100)
        if not _TOKEN.fullmatch(token) or any(e.upload_id == token for e in entries):
            continue
        try:
            files_model.staged_pdf_info(config, token)
        except storage.StorageError:
            raise ValidationError(_("An uploaded file has expired. Please upload it again."),
                                  field="files") from None
        role = _str(f.get("role"), 20)
        entries.append(FileEntry(key=f"upload:{token}",
                                 role=role if role in files_model.ROLES else None))
    if not entries:
        raise ValidationError(_("Include at least one file."), field="files")
    return ImportRow(name=name, designer=designer or None, tags=tag_refs, files=entries)


def _commit_row(conn: sqlite3.Connection, config: Config, raw: Any) -> dict:
    try:
        row = _parse_row(config, raw)
        pattern_id = import_row(conn, config, row)
    except ValidationError as exc:
        return {"ok": False, "error": exc.message, "field": exc.field}
    except storage.StorageError:
        return {"ok": False, "field": "files",
                "error": _("An uploaded file has expired. Please upload it again.")}
    except Exception:
        log.exception("Bulk import of a pattern failed")
        return {"ok": False, "error": _("This pattern could not be imported.")}
    return {"ok": True, "pattern_id": pattern_id, "name": row.name,
            "url": f"/patterns/{pattern_id}"}


@router.post("/import")
def import_commit(body: JsonBody, conn: DB, config: Cfg):
    """Body: {"rows": [{"name", "designer", "tags": {kind: ["id:<id>" | "new:<name>"]},
    "files": [{"upload_id", "role"}]}]}. Each row is imported in its own transaction;
    returns {"results": [{"ok": true, "pattern_id", "name", "url"} |
    {"ok": false, "error", "field"}]} in the order of the rows."""
    rows = body.get("rows") if isinstance(body, dict) else None
    if not isinstance(rows, list) or not rows:
        return JSONResponse({"error": "invalid request"}, status_code=400)
    return JSONResponse({"results": [_commit_row(conn, config, raw) for raw in rows]})
