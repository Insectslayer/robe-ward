"""Settings → Lists (SPEC §6.7): tags of every kind and sizes/size systems.

Plain forms, no JavaScript: every action posts and redirects back (303) to the row it changed
(``#t<id>``, ``#s<id>``, ``#k<first size id>``) with the "saved" message. Invalid input
re-renders the page (400) with the message next to the form it came from. Confirmations are
inline ``<details>`` panels.
"""

import sqlite3
from typing import Annotated
from urllib.parse import urlencode

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from robeward.models import NotFound, ValidationError, vocab_admin
from robeward.models import tags as tags_model
from robeward.web import flash
from robeward.web.deps import DbConn
from robeward.web.render import render

router = APIRouter()

#: Tabs of Settings → Lists, in order: (kind or "sizes", label, url).
TABS = [
    ("garment_type", "Typy oděvů", "/settings/lists/garment_type"),
    ("audience", "Pro koho", "/settings/lists/audience"),
    ("fabric", "Látky", "/settings/lists/fabric"),
    ("general", "Štítky", "/settings/lists/general"),
    ("sizes", "Velikosti", "/settings/sizes"),
]
TAG_ACTIONS = ("rename", "color", "hide", "show", "up", "down")
SIZE_ACTIONS = TAG_ACTIONS

Text = Annotated[str, Form()]


def _saved(url: str) -> RedirectResponse:
    response = RedirectResponse(url, status_code=303)
    flash.set(response, "saved")
    return response


def _error_message(exc: ValidationError) -> str:
    return next(iter(exc.errors.values()))


# --- tags ---------------------------------------------------------------------------------------


@router.get("/settings")
@router.get("/settings/lists")
def settings_home():
    return RedirectResponse(TABS[0][2], status_code=303)


def _check_kind(kind: str) -> None:
    if kind not in tags_model.TAG_KINDS:
        raise HTTPException(404)


def _render_tags(request: Request, conn: sqlite3.Connection, kind: str,
                 error: dict | None = None, status_code: int = 200):
    return render(request, "settings/lists.html", {
        "tabs": TABS,
        "current": kind,
        "kind": kind,
        "kind_label": dict((k, label) for k, label, _ in TABS)[kind],
        "tags": vocab_admin.list_tags(conn, kind),
        "colors": vocab_admin.colors(conn),
        "error": error or {},
    }, status_code=status_code)


def _tag_in_kind(conn: sqlite3.Connection, kind: str, tag_id: int) -> dict:
    _check_kind(kind)
    tag = tags_model.get_tag(conn, tag_id)
    if tag is None or tag["kind"] != kind:
        raise HTTPException(404)
    return tag


@router.get("/settings/lists/{kind}")
def tag_list(kind: str, request: Request, conn: DbConn):
    _check_kind(kind)
    return _render_tags(request, conn, kind)


@router.post("/settings/lists/{kind}")
def tag_create(kind: str, request: Request, conn: DbConn, name: Text = "", color: Text = ""):
    _check_kind(kind)
    try:
        tag_id = vocab_admin.create_tag(conn, kind, name, color or None)
    except ValidationError as exc:
        return _render_tags(request, conn, kind, {"key": "new", "message": _error_message(exc),
                                                  "value": name}, 400)
    return _saved(f"/settings/lists/{kind}#t{tag_id}")


@router.post("/settings/lists/{kind}/{tag_id}")
def tag_action(kind: str, tag_id: int, request: Request, conn: DbConn, action: Text = "",
               name: Text = "", color: Text = ""):
    _tag_in_kind(conn, kind, tag_id)
    if action not in TAG_ACTIONS:
        raise HTTPException(400, "Neznámá akce.")
    try:
        if action == "rename":
            vocab_admin.rename_tag(conn, tag_id, name)
        elif action == "color":
            vocab_admin.set_tag_color(conn, tag_id, color or None)
        elif action in ("hide", "show"):
            vocab_admin.set_tag_hidden(conn, tag_id, action == "hide")
        else:
            vocab_admin.move_tag(conn, tag_id, action)
    except ValidationError as exc:
        return _render_tags(request, conn, kind, {"key": f"tag-{tag_id}",
                                                  "message": _error_message(exc),
                                                  "value": name}, 400)
    return _saved(f"/settings/lists/{kind}#t{tag_id}")


@router.post("/settings/lists/{kind}/{tag_id}/merge")
def tag_merge(kind: str, tag_id: int, request: Request, conn: DbConn, target: Text = ""):
    _tag_in_kind(conn, kind, tag_id)
    try:
        target_id = int(target)
    except ValueError:
        target_id = 0
    try:
        vocab_admin.merge_tag(conn, tag_id, target_id)
    except (ValidationError, NotFound) as exc:
        message = _error_message(exc) if isinstance(exc, ValidationError) else \
            "Vyberte položku, do které se má sloučit."
        return _render_tags(request, conn, kind, {"key": f"tag-{tag_id}", "message": message},
                            400)
    return _saved(f"/settings/lists/{kind}#t{target_id}")


@router.post("/settings/lists/{kind}/{tag_id}/delete")
def tag_delete(kind: str, tag_id: int, request: Request, conn: DbConn):
    _tag_in_kind(conn, kind, tag_id)
    try:
        vocab_admin.delete_tag(conn, tag_id)
    except ValidationError as exc:
        return _render_tags(request, conn, kind, {"key": f"tag-{tag_id}",
                                                  "message": _error_message(exc)}, 400)
    return _saved(f"/settings/lists/{kind}")


# --- sizes --------------------------------------------------------------------------------------


def _render_sizes(request: Request, conn: sqlite3.Connection, error: dict | None = None,
                  status_code: int = 200, open_kind: str | None = None):
    """Size systems are collapsed; ``?open=<kind>`` (or ``open_kind``) expands one of them."""
    return render(request, "settings/sizes.html", {
        "tabs": TABS,
        "current": "sizes",
        "systems": vocab_admin.list_systems(conn),
        "colors": vocab_admin.colors(conn),
        "error": error or {},
        "open_kind": open_kind if open_kind is not None else request.query_params.get("open"),
    }, status_code=status_code)


def _sizes_url(kind: str, anchor: str) -> str:
    """Back to the sizes page with ``kind``'s system expanded, scrolled to ``anchor``."""
    return f"/settings/sizes?{urlencode({'open': kind})}{anchor}"


def _kind_of(conn: sqlite3.Connection, size_id: int) -> str:
    return conn.execute("SELECT kind FROM sizes WHERE id = ?", (size_id,)).fetchone()[0]


def _system_anchor(conn: sqlite3.Connection, kind: str) -> str:
    row = conn.execute("SELECT min(id) FROM sizes WHERE kind = ?", (kind,)).fetchone()
    return f"#k{row[0]}" if row and row[0] else ""


@router.get("/settings/sizes")
def size_list(request: Request, conn: DbConn):
    return _render_sizes(request, conn)


@router.post("/settings/sizes")
def size_add(request: Request, conn: DbConn, kind: Text = "", labels: Text = "",
             form_key: Text = "new"):
    """Add sizes to a system (``kind``); a new ``kind`` creates the system."""
    try:
        new_ids = vocab_admin.add_sizes(conn, kind, labels)
    except ValidationError as exc:
        key = form_key if form_key.startswith("add-") else "new"
        return _render_sizes(request, conn, {"key": key, "message": _error_message(exc),
                                             "kind": kind, "value": labels}, 400, open_kind=kind)
    return _saved(_sizes_url(_kind_of(conn, new_ids[0]), f"#s{new_ids[0]}"))


@router.post("/settings/sizes/system")
def system_action(request: Request, conn: DbConn, kind: Text = "", action: Text = "",
                  name: Text = "", color: Text = ""):
    if action not in ("rename", "color"):
        raise HTTPException(400, "Neznámá akce.")
    anchor = _system_anchor(conn, kind)
    if not anchor:
        raise HTTPException(404)
    try:
        if action == "rename":
            vocab_admin.rename_system(conn, kind, name)
        else:
            vocab_admin.set_system_color(conn, kind, color or None)
    except ValidationError as exc:
        return _render_sizes(request, conn, {"key": f"system-{anchor}",
                                             "message": _error_message(exc), "value": name}, 400,
                             open_kind=kind)
    new_kind = name.strip() if action == "rename" else kind
    return _saved(_sizes_url(new_kind, _system_anchor(conn, new_kind) or anchor))


def _size_or_404(conn: sqlite3.Connection, size_id: int) -> None:
    if conn.execute("SELECT 1 FROM sizes WHERE id = ?", (size_id,)).fetchone() is None:
        raise HTTPException(404)


@router.post("/settings/sizes/{size_id}")
def size_action(size_id: int, request: Request, conn: DbConn, action: Text = "",
                name: Text = "", color: Text = ""):
    _size_or_404(conn, size_id)
    if action not in SIZE_ACTIONS:
        raise HTTPException(400, "Neznámá akce.")
    try:
        if action == "rename":
            vocab_admin.rename_size(conn, size_id, name)
        elif action == "color":
            vocab_admin.set_size_color(conn, size_id, color or None)
        elif action in ("hide", "show"):
            vocab_admin.set_size_hidden(conn, size_id, action == "hide")
        else:
            vocab_admin.move_size(conn, size_id, action)
    except ValidationError as exc:
        return _render_sizes(request, conn, {"key": f"size-{size_id}",
                                             "message": _error_message(exc), "value": name}, 400,
                             open_kind=_kind_of(conn, size_id))
    return _saved(_sizes_url(_kind_of(conn, size_id), f"#s{size_id}"))


@router.post("/settings/sizes/{size_id}/delete")
def size_delete(size_id: int, conn: DbConn):
    _size_or_404(conn, size_id)
    kind = _kind_of(conn, size_id)
    vocab_admin.delete_size(conn, size_id)
    anchor = _system_anchor(conn, kind)
    return _saved(_sizes_url(kind, anchor) if anchor else "/settings/sizes")
