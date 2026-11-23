"""Delete, trash and restore (SPEC §6.8): moving patterns to the trash and back, the trash page,
permanent deletion and emptying the trash."""

from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse

from robeward.models import patterns
from robeward.web import flash
from robeward.web.deps import AppConfig, DbConn
from robeward.web.render import render

router = APIRouter()


def _redirect(url: str, flash_key: str | None = None, flash_id: int | None = None):
    response = RedirectResponse(url, status_code=303)
    if flash_key:
        flash.set(response, flash_key, flash_id)
    return response


def _local_referer(request: Request) -> str | None:
    """The path of a same-origin Referer (never an absolute URL to elsewhere)."""
    referer = request.headers.get("referer")
    if not referer:
        return None
    parts = urlsplit(referer)
    if parts.netloc and parts.netloc != request.headers.get("host"):
        return None
    path = parts.path or "/"
    if not path.startswith("/") or path.startswith("//"):
        return None
    return path + (f"?{parts.query}" if parts.query else "")


@router.post("/patterns/{pid}/delete")
def delete(pid: int, conn: DbConn):
    """Move to the trash; back to the library with an Undo in the flash message."""
    if not patterns.trash(conn, pid):
        raise HTTPException(404)
    return _redirect("/", "trashed", pid)


@router.post("/patterns/{pid}/restore")
def restore(pid: int, request: Request, conn: DbConn):
    """Take a pattern out of the trash (also the flash Undo); back to where it was clicked."""
    row = patterns.get(conn, pid, include_deleted=True)
    if row is None:
        raise HTTPException(404)
    restored = patterns.restore(conn, pid)
    back = _local_referer(request) or f"/patterns/{pid}"
    return _redirect(back, "restored" if restored else None)


@router.post("/patterns/{pid}/purge")
def purge(pid: int, conn: DbConn, config: AppConfig):
    """Delete permanently; only patterns in the trash (404 otherwise)."""
    if not patterns.purge(conn, config, pid):
        raise HTTPException(404)
    return _redirect("/trash", "purged")


@router.get("/trash")
def trash_page(request: Request, conn: DbConn, config: AppConfig):
    rows = conn.execute(
        """
        SELECT p.id, p.name, p.deleted_at,
               (SELECT count(*) FROM pattern_files f
                WHERE f.pattern_id = p.id AND f.kind != 'cover') AS file_count,
               EXISTS (SELECT 1 FROM pattern_files f
                       WHERE f.pattern_id = p.id AND f.kind = 'cover') AS has_cover
        FROM patterns p WHERE p.deleted_at IS NOT NULL
        ORDER BY p.deleted_at DESC, p.id DESC
        """
    ).fetchall()
    return render(request, "trash.html", {
        "section": "trash",
        "items": [dict(r) for r in rows],
        "retention_days": config.trash_retention_days,
    })


@router.post("/trash/empty")
def empty(conn: DbConn, config: AppConfig):
    patterns.empty_trash(conn, config)
    return _redirect("/trash", "trash_emptied")
