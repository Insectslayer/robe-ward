"""Settings → Lists: vocabulary management (SPEC §6.7).

Pages work without JavaScript: every action is a small form; destructive ones (delete,
merge, deleting a size in use) are confirmed in an expandable confirmation panel that
states how many patterns are affected. Validation errors re-render the page (422) with
the message next to the entry.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from robeward import sizes
from robeward.i18n import N_, _
from robeward.models import NotFound, ValidationError
from robeward.models import vocab_admin as va
from robeward.web.deps import DB
from robeward.web.render import is_htmx, render

router = APIRouter()

# vocab -> tab label (msgid)
TABS = {
    "garment_type": N_("Garment types"),
    "audience": N_("Audiences"),
    "general": N_("Tags"),
    "size_system": N_("Size systems"),
    "measurement_type": N_("Measurement types"),
}

ENTRY_ACTIONS = ("rename", "reset_name", "hide", "show", "up", "down")
SIZE_ACTIONS = ("rename", "up", "down")


def _check_vocab(vocab: str) -> None:
    if vocab not in TABS:
        raise HTTPException(404)


def _redirect(request: Request, url: str):
    headers = {"HX-Redirect": url} if is_htmx(request) else None
    return RedirectResponse(url, status_code=303, headers=headers)


def _list_url(vocab: str, entry_id: int | None = None) -> str:
    return f"/settings/lists/{vocab}" + (f"#entry-{entry_id}" if entry_id else "")


def _render_list(request: Request, conn, vocab: str, errors: dict | None = None,
                 form: dict | None = None, status_code: int = 200):
    return render(request, "settings/lists.html", {
        "vocab": vocab,
        "tabs": TABS,
        "entries": va.list_entries(conn, vocab),
        "errors": errors or {},
        "form": form or {},
    }, status_code=status_code)


def _render_sizes(request: Request, conn, system: dict, errors: dict | None = None,
                  form: dict | None = None, status_code: int = 200):
    return render(request, "settings/sizes.html", {
        "vocab": "size_system",
        "tabs": TABS,
        "system": system,
        "errors": errors or {},
        "form": form or {},
    }, status_code=status_code)


def _entry_or_404(conn, vocab: str, entry_id: int) -> dict:
    try:
        return va.get_entry(conn, vocab, entry_id)
    except NotFound:
        raise HTTPException(404) from None


@router.get("/settings")
@router.get("/settings/lists")
def settings_home():
    return RedirectResponse(_list_url("garment_type"), status_code=303)


@router.get("/settings/lists/{vocab}")
def list_page(vocab: str, request: Request, conn: DB):
    _check_vocab(vocab)
    return _render_list(request, conn, vocab)


@router.post("/settings/lists/{vocab}")
def create_entry(vocab: str, request: Request, conn: DB,
                 name: Annotated[str, Form()] = "",
                 sizes_text: Annotated[str, Form(alias="sizes")] = ""):
    _check_vocab(vocab)
    try:
        entry_id = va.create_entry(conn, vocab, name, sizes.parse_size_labels(sizes_text))
    except ValidationError as exc:
        return _render_list(request, conn, vocab, {"create": exc.message},
                            {"name": name, "sizes": sizes_text}, status_code=422)
    return _redirect(request, _list_url(vocab, entry_id))


@router.get("/settings/lists/{vocab}/{entry_id}")
def entry_page(vocab: str, entry_id: int, request: Request, conn: DB):
    """Sizes of a size system; other vocabularies have no per-entry page."""
    _check_vocab(vocab)
    if vocab != "size_system":
        _entry_or_404(conn, vocab, entry_id)
        return RedirectResponse(_list_url(vocab, entry_id), status_code=303)
    return _render_sizes(request, conn, _entry_or_404(conn, vocab, entry_id))


@router.post("/settings/lists/{vocab}/{entry_id}")
def update_entry(vocab: str, entry_id: int, request: Request, conn: DB,
                 action: Annotated[str, Form()] = "",
                 name: Annotated[str, Form()] = ""):
    _check_vocab(vocab)
    _entry_or_404(conn, vocab, entry_id)
    if action not in ENTRY_ACTIONS:
        raise HTTPException(400)
    try:
        if action == "rename":
            va.rename_entry(conn, vocab, entry_id, name)
        elif action == "reset_name":
            va.reset_name(conn, vocab, entry_id)
        elif action in ("hide", "show"):
            va.set_hidden(conn, vocab, entry_id, action == "hide")
        else:
            va.move_entry(conn, vocab, entry_id, -1 if action == "up" else 1)
    except ValidationError as exc:
        return _render_list(request, conn, vocab, {entry_id: exc.message},
                            {"entry_id": entry_id, "name": name}, status_code=422)
    return _redirect(request, _list_url(vocab, entry_id))


@router.post("/settings/lists/{vocab}/{entry_id}/merge")
def merge_entry(vocab: str, entry_id: int, request: Request, conn: DB,
                target: Annotated[int | None, Form()] = None):
    _check_vocab(vocab)
    _entry_or_404(conn, vocab, entry_id)
    if vocab == "size_system":
        raise HTTPException(404)
    try:
        if target is None:
            raise ValidationError(_("Choose an entry to merge into."), field="target")
        try:
            va.merge_entries(conn, vocab, entry_id, target)
        except NotFound:
            raise ValidationError(_("Choose an entry to merge into."), field="target") from None
    except ValidationError as exc:
        return _render_list(request, conn, vocab, {entry_id: exc.message},
                            {"entry_id": entry_id}, status_code=422)
    return _redirect(request, _list_url(vocab, target))


@router.post("/settings/lists/{vocab}/{entry_id}/delete")
def delete_entry(vocab: str, entry_id: int, request: Request, conn: DB):
    _check_vocab(vocab)
    _entry_or_404(conn, vocab, entry_id)
    try:
        va.delete_entry(conn, vocab, entry_id)
    except ValidationError as exc:
        return _render_list(request, conn, vocab, {entry_id: exc.message},
                            {"entry_id": entry_id}, status_code=422)
    return _redirect(request, _list_url(vocab))


# --- sizes of a size system ---------------------------------------------------------------

def _sizes_url(system_id: int, size_id: int | None = None) -> str:
    return f"/settings/lists/size_system/{system_id}" + (f"#size-{size_id}" if size_id else "")


@router.post("/settings/lists/size_system/{system_id}/sizes")
def add_sizes(system_id: int, request: Request, conn: DB,
              labels: Annotated[str, Form()] = ""):
    system = _entry_or_404(conn, "size_system", system_id)
    try:
        ids = va.add_sizes(conn, system_id, sizes.parse_size_labels(labels))
    except ValidationError as exc:
        return _render_sizes(request, conn, system, {"add": exc.message}, {"labels": labels},
                             status_code=422)
    return _redirect(request, _sizes_url(system_id, ids[-1]))


@router.post("/settings/lists/size_system/{system_id}/sizes/{size_id}")
def update_size(system_id: int, size_id: int, request: Request, conn: DB,
                action: Annotated[str, Form()] = "",
                label: Annotated[str, Form()] = ""):
    system = _entry_or_404(conn, "size_system", system_id)
    if action not in SIZE_ACTIONS:
        raise HTTPException(400)
    try:
        if action == "rename":
            va.rename_size(conn, system_id, size_id, label)
        else:
            va.move_size(conn, system_id, size_id, -1 if action == "up" else 1)
    except NotFound:
        raise HTTPException(404) from None
    except ValidationError as exc:
        return _render_sizes(request, conn, system, {size_id: exc.message},
                             {"size_id": size_id, "label": label}, status_code=422)
    return _redirect(request, _sizes_url(system_id, size_id))


@router.post("/settings/lists/size_system/{system_id}/sizes/{size_id}/delete")
def delete_size(system_id: int, size_id: int, request: Request, conn: DB):
    system = _entry_or_404(conn, "size_system", system_id)
    try:
        va.delete_size(conn, system_id, size_id)
    except NotFound:
        raise HTTPException(404) from None
    except ValidationError as exc:
        return _render_sizes(request, conn, system, {size_id: exc.message},
                             {"size_id": size_id}, status_code=422)
    return _redirect(request, _sizes_url(system_id))
