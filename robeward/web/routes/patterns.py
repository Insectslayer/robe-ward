"""Pattern pages: detail (SPEC §6.2), Add (§6.4), Edit (§6.6), quick notes and the ZIP download.

Add and Edit share one form (``patterns/form.html``). It posts as a plain form; the Alpine
component ``patternForm`` (static/js/pattern_form.js) keeps these fields in sync:

- ``name``, ``fabric_notes``, ``hardware``, ``notes``, ``is_made``, ``is_favorite``;
- ``tag`` (repeated tag id) and ``new_tag`` (repeated ``"<kind>:<name>"``: a tag created inline,
  stored with ``tags.find_or_create`` in the same transaction as the pattern, so a failed save
  creates no tags);
- ``size`` (repeated size id);
- new files: ``new_file`` (repeated staged id) with ``new_kind_<id>``, ``new_label_<id>`` and
  ``new_dup_ok_<id>`` (duplicate acknowledged; only kept for the re-rendered form);
- ``cover_only`` (repeated staged id): uploads that are only a cover source ("Jen jako náhled");
- existing files (Edit): ``file_id`` (repeated) with ``file_kind_<id>``, ``file_label_<id>``,
  ``file_replace_<id>`` (staged id of the new content) and ``file_remove`` (repeated id);
- ``cover``: ``keep``, ``none``, ``staged:<staged id>`` or ``file:<file id>``; ``cover_touched``;
- ``updated_at`` (Edit, optimistic concurrency) and ``overwrite`` (save despite a conflict).

On an error the whole form is rendered again from the posted values, so nothing typed or
uploaded is lost (staged uploads are looked up again in the staging area).
"""

import unicodedata
from dataclasses import dataclass, field, replace
from typing import Annotated, Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse, StreamingResponse
from starlette.datastructures import FormData

from robeward import covers, db, filetypes, staging
from robeward.filetypes import FileType
from robeward.models import ConflictError, NotFound, ValidationError, patterns
from robeward.models import files as files_model
from robeward.models import sizes as sizes_model
from robeward.models import tags as tags_model
from robeward.web import flash
from robeward.web.deps import AppConfig, DbConn
from robeward.web.render import is_htmx, render

router = APIRouter()

MAX_FORM_FIELDS = 20_000
MSG_MISSING_UPLOADS = ("Některé nahrané soubory už nejsou k dispozici (nahrané soubory se "
                       "uchovávají 24 hodin). Nahrajte je prosím znovu.")


async def _form_data(request: Request) -> FormData:
    return await request.form(max_fields=MAX_FORM_FIELDS)


PostedForm = Annotated[FormData, Depends(_form_data)]


# --- the form's values --------------------------------------------------------------------------


@dataclass
class FormState:
    """The values of the pattern form, from the database (Edit) or from a POST."""

    data: patterns.PatternInput = field(default_factory=patterns.PatternInput)
    new_tags: list[tuple[str, str]] = field(default_factory=list)
    new_files: list[dict] = field(default_factory=list)  # {staged_id, kind, label, dup_ok}
    cover_only: list[str] = field(default_factory=list)
    file_ids: list[int] = field(default_factory=list)
    file_edits: dict[int, dict] = field(default_factory=dict)  # id -> {kind, label, dup_ok}
    file_remove: list[int] = field(default_factory=list)
    file_replace: dict[int, str] = field(default_factory=dict)
    cover: str = "keep"
    cover_touched: bool = False
    updated_at: str | None = None
    overwrite: bool = False
    errors: dict[str, str] = field(default_factory=dict)

    def tag_ids(self) -> list[int]:
        return self.data.all_tag_ids()

    def cover_spec(self, editing: bool) -> patterns.CoverSpec:
        if self.cover.startswith("staged:"):
            return {"staged_id": self.cover.removeprefix("staged:")}
        if self.cover.startswith("file:"):
            return {"file_id": _int(self.cover.removeprefix("file:"))}
        if self.cover == "none":
            return "remove" if editing else None
        return "keep" if editing else None

    def new_file_specs(self) -> list[patterns.NewFile]:
        return [{"staged_id": f["staged_id"], "kind": f["kind"], "label": f["label"]}
                for f in self.new_files]

    def file_changes(self) -> patterns.FileChanges:
        removed = set(self.file_remove)
        return {
            "add": self.new_file_specs(),
            "edit": [{"file_id": fid, "kind": e["kind"], "label": e["label"]}
                     for fid, e in self.file_edits.items() if fid not in removed],
            "remove": self.file_remove,
            "replace": [{"file_id": fid, "staged_id": sid}
                        for fid, sid in self.file_replace.items() if fid not in removed],
        }

    def staged_ids(self) -> list[str]:
        return ([f["staged_id"] for f in self.new_files] + self.cover_only
                + list(self.file_replace.values()))

    def drop_staged(self, missing: set[str]) -> None:
        """Forget staged files that no longer exist (e.g. cleaned up after 24 h)."""
        self.new_files = [f for f in self.new_files if f["staged_id"] not in missing]
        self.cover_only = [s for s in self.cover_only if s not in missing]
        self.file_replace = {k: v for k, v in self.file_replace.items() if v not in missing}
        if self.cover.removeprefix("staged:") in missing:
            self.cover = "keep"


def _int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _ints(values: list) -> list[int]:
    return list(dict.fromkeys(i for i in (_int(v) for v in values) if i is not None))


def _unique(values: list) -> list[str]:
    return list(dict.fromkeys(str(v) for v in values if v))


def parse_form(form: FormData) -> FormState:
    """The posted form as a ``FormState``; invalid new tag names land in ``errors``."""
    state = FormState()

    def text(key: str) -> str:
        value = form.get(key)
        return value if isinstance(value, str) else ""

    new_tags = []
    for raw in form.getlist("new_tag"):
        kind, _, name = str(raw).partition(":")
        if kind not in tags_model.TAG_KINDS:
            continue
        try:
            new_tags.append((kind, tags_model.clean_name(name)))
        except ValidationError as exc:
            state.errors[f"tags_{kind}"] = exc.errors["name"]
    state.new_tags = list(dict.fromkeys(new_tags))
    state.data = patterns.PatternInput(
        name=text("name"),
        fabric_notes=text("fabric_notes"),
        hardware=text("hardware"),
        notes=text("notes"),
        is_made=bool(form.get("is_made")),
        is_favorite=bool(form.get("is_favorite")),
        tag_ids=_ints(form.getlist("tag")),
        size_ids=_ints(form.getlist("size")),
    )
    state.new_files = [
        {"staged_id": sid, "kind": text(f"new_kind_{sid}") or None,
         "label": text(f"new_label_{sid}"), "dup_ok": bool(form.get(f"new_dup_ok_{sid}"))}
        for sid in _unique(form.getlist("new_file"))
    ]
    state.cover_only = _unique(form.getlist("cover_only"))
    state.file_ids = _ints(form.getlist("file_id"))
    state.file_edits = {
        fid: {"kind": text(f"file_kind_{fid}") or None, "label": text(f"file_label_{fid}"),
              "dup_ok": bool(form.get(f"file_dup_ok_{fid}"))}
        for fid in state.file_ids
    }
    state.file_remove = _ints(form.getlist("file_remove"))
    state.file_replace = {fid: text(f"file_replace_{fid}") for fid in state.file_ids
                          if text(f"file_replace_{fid}")}
    state.cover = text("cover") or "keep"
    state.cover_touched = bool(form.get("cover_touched"))
    state.updated_at = text("updated_at") or None
    state.overwrite = bool(form.get("overwrite"))
    return state


def state_from_pattern(conn, pattern_id: int, row: dict) -> FormState:
    """The Edit form's values for a stored pattern."""
    files = files_model.list_files(conn, pattern_id, include_cover=False)
    return FormState(
        data=patterns.input_for(conn, pattern_id),
        file_ids=[f["id"] for f in files],
        file_edits={f["id"]: {"kind": f["kind"], "label": f["label"] or "", "dup_ok": False}
                    for f in files},
        cover="keep",
        updated_at=row["updated_at"],
    )


# --- rendering the form -------------------------------------------------------------------------


def _type_label(file_type: str | None) -> str:
    try:
        return filetypes.TYPE_LABELS[FileType(file_type)]
    except ValueError:
        return file_type or ""


def _staged_view(config, staged_id: str) -> dict | None:
    item = staging.get_staged(config, staged_id)
    if item is None:
        return None
    data = item.as_dict()
    data["type_label"] = _type_label(data["type"])
    return data


def _tag_view(tag: dict) -> dict:
    return {"id": tag["id"], "name": tag["name"], "color": tag["color"]}


def _tags_view(conn, state: FormState) -> dict[str, list[dict]]:
    grouped: dict[str, list[dict]] = {kind: [] for kind in tags_model.TAG_KINDS}
    for tag in tags_model.get_tags(conn, state.tag_ids()):
        grouped[tag["kind"]].append(_tag_view(tag))
    for kind, name in state.new_tags:
        if not any(t["name"] == name for t in grouped[kind]):
            grouped[kind].append({"id": None, "name": name, "color": None})
    return grouped


def _sizes_view(conn, state: FormState) -> dict:
    selected = set(state.data.size_ids)
    systems = []
    for system in sizes_model.systems(conn, include_hidden=True):
        sizes = [{"id": s["id"], "label": s["label"], "color": s["color"]}
                 for s in system["sizes"] if not s["is_hidden"] or s["id"] in selected]
        if sizes:
            systems.append({"kind": system["kind"], "sizes": sizes})
    known = {s["id"] for system in systems for s in system["sizes"]}
    return {"systems": systems, "selected": [i for i in state.data.size_ids if i in known]}


def _existing_files_view(conn, config, pattern_id: int, state: FormState,
                         errors: dict[str, str]) -> list[dict]:
    removed = set(state.file_remove)
    views = []
    for f in files_model.list_files(conn, pattern_id, include_cover=False):
        edit = state.file_edits.get(f["id"], {})
        replacement = state.file_replace.get(f["id"])
        views.append({
            "id": f["id"],
            "name": f["original_filename"] or f["display_name"],
            "kind": edit.get("kind") or f["kind"],
            "label": edit.get("label", f["label"] or "") or "",
            "type": f["type"],
            "type_label": _type_label(f["type"]),
            "page_count": f["page_count"],
            "paper_size": f["paper_size"],
            "size_bytes": f["size_bytes"],
            "can_be_cover": f["type"] in filetypes.COVER_SOURCE_TYPES,
            "accepted_kinds": [k for k in filetypes.FILE_KINDS
                               if filetypes.accepted_for_kind(k, f["type"])],
            "remove": f["id"] in removed,
            "replace": _staged_view(config, replacement) if replacement else None,
            "dup_ok": bool(edit.get("dup_ok")),
            "error": errors.get(f"file:{f['id']}"),
        })
    return views


def render_form(request: Request, conn, config, state: FormState, *, pattern: dict | None = None,
                errors: dict[str, str] | None = None, conflict: bool = False,
                status_code: int = 200):
    errors = dict(errors or {})
    new_files = []
    for spec in state.new_files:
        view = _staged_view(config, spec["staged_id"])
        if view is None:
            continue
        view.update(kind=spec["kind"] or view["suggested_kind"], label=spec["label"] or "",
                    dup_ok=spec["dup_ok"], error=errors.get(f"file:{spec['staged_id']}"))
        new_files.append(view)
    cover_only = [v for v in (_staged_view(config, sid) for sid in state.cover_only) if v]
    existing = (_existing_files_view(conn, config, pattern["id"], state, errors)
                if pattern else [])
    has_cover = bool(pattern and covers.get_cover(conn, pattern["id"]))
    cover = state.cover
    if cover == "keep" and not has_cover:
        cover = "none"
    form_state = {
        "mode": "edit" if pattern else "new",
        "patternId": pattern["id"] if pattern else None,
        "name": state.data.name,
        "nameAuto": not state.data.name.strip(),
        "newFiles": new_files,
        "coverOnly": cover_only,
        "existingFiles": existing,
        "cover": cover,
        "coverTouched": state.cover_touched or bool(pattern),
        "hasCover": has_cover,
        "kindLabels": {k: filetypes.KIND_LABELS[k] for k in filetypes.FILE_KINDS},
        "typeLabels": {str(t): label for t, label in filetypes.TYPE_LABELS.items()},
    }
    # One summary line per message (file errors repeat under "files").
    summary = list(dict.fromkeys(v for k, v in errors.items() if not k.startswith("file:")))
    ctx = {
        "section": "edit" if pattern else "new",
        "pattern": pattern,
        "state": state,
        "data": state.data,
        "form_state": form_state,
        "tags": _tags_view(conn, state),
        "sizes": _sizes_view(conn, state),
        "errors": errors,
        "error_summary": summary,
        "conflict": conflict,
    }
    return render(request, "patterns/form.html", ctx, status_code=status_code)


# --- saving -------------------------------------------------------------------------------------


def _with_new_tags(conn, state: FormState) -> patterns.PatternInput:
    """The input with inline-created tags added (call inside the save transaction)."""
    ids = state.tag_ids() + [tags_model.find_or_create(conn, kind, name)
                             for kind, name in state.new_tags]
    return replace(state.data, tag_ids=ids)


def _saved(pattern_id: int, key: str) -> RedirectResponse:
    response = RedirectResponse(f"/patterns/{pattern_id}", status_code=303)
    flash.set(response, key)
    return response


@router.get("/patterns/new")
def new_form(request: Request, conn: DbConn, config: AppConfig):
    return render_form(request, conn, config, FormState(cover="none"))


@router.post("/patterns")
def create(request: Request, conn: DbConn, config: AppConfig, form: PostedForm):
    state = parse_form(form)
    try:
        if state.errors:
            raise ValidationError(state.errors)
        with db.transaction(conn):
            pattern_id = patterns.create(conn, config, _with_new_tags(conn, state),
                                         state.new_file_specs(), state.cover_spec(False))
    except ValidationError as exc:
        return render_form(request, conn, config, state, errors=exc.errors, status_code=422)
    except staging.MissingUploads as exc:
        state.drop_staged(set(exc.staged_ids))
        return render_form(request, conn, config, state, errors={"files": MSG_MISSING_UPLOADS},
                           status_code=422)
    return _saved(pattern_id, "created")


def _active_pattern(conn, pattern_id: int) -> dict:
    row = patterns.get(conn, pattern_id)
    if row is None:
        raise HTTPException(404)
    return row


@router.get("/patterns/{pid}/edit")
def edit_form(pid: int, request: Request, conn: DbConn, config: AppConfig):
    row = _active_pattern(conn, pid)
    return render_form(request, conn, config, state_from_pattern(conn, pid, row), pattern=row)


@router.post("/patterns/{pid}")
def update(pid: int, request: Request, conn: DbConn, config: AppConfig, form: PostedForm):
    row = _active_pattern(conn, pid)
    state = parse_form(form)
    try:
        if state.errors:
            raise ValidationError(state.errors)
        with db.transaction(conn):
            patterns.update(conn, config, pid, _with_new_tags(conn, state),
                            None if state.overwrite else state.updated_at,
                            state.file_changes(), state.cover_spec(True))
    except ValidationError as exc:
        return render_form(request, conn, config, state, pattern=row, errors=exc.errors,
                           status_code=422)
    except staging.MissingUploads as exc:
        state.drop_staged(set(exc.staged_ids))
        return render_form(request, conn, config, state, pattern=row,
                           errors={"files": MSG_MISSING_UPLOADS}, status_code=422)
    except ConflictError:
        return render_form(request, conn, config, state, pattern=row, conflict=True,
                           status_code=409)
    except NotFound:
        raise HTTPException(404) from None
    return _saved(pid, "saved")


# --- detail -------------------------------------------------------------------------------------


@router.get("/patterns/{pid}")
def detail(pid: int, request: Request, conn: DbConn, sort: str = "kind"):
    sort = "name" if sort == "name" else "kind"
    info = patterns.detail(conn, pid, sort, include_deleted=True)
    if info is None:
        raise HTTPException(404)
    info["files"] = [f for f in info["files"] if f["kind"] != "cover"]
    return render(request, "patterns/detail.html", {**info, "sort": sort, "pid": pid})


# --- quick notes (§6.2) ---------------------------------------------------------------------------


def _notes_view(request: Request, conn, pid: int):
    row = patterns.get(conn, pid, include_deleted=True)
    if row is None:
        raise HTTPException(404)
    return render(request, "partials/pattern_notes.html",
                  {"pattern": row, "in_trash": row["deleted_at"] is not None})


def _notes_form(request: Request, row: dict, notes: str | None, updated_at: str | None,
                conflict: bool = False, status_code: int = 200):
    ctx = {"pattern": row, "notes": notes, "updated_at": updated_at, "conflict": conflict}
    template = "partials/pattern_notes_form.html" if is_htmx(request) else "patterns/notes.html"
    return render(request, template, ctx, status_code=status_code)


@router.get("/patterns/{pid}/notes")
def notes_form(pid: int, request: Request, conn: DbConn, view: bool = False):
    """The quick-notes editor (htmx partial, or a page without JS); ``?view=1`` = cancel."""
    if view:
        return _notes_view(request, conn, pid)
    row = _active_pattern(conn, pid)
    return _notes_form(request, row, row["notes"], row["updated_at"])


@router.post("/patterns/{pid}/notes")
def save_notes(pid: int, request: Request, conn: DbConn, form: PostedForm):
    notes = form.get("notes")
    notes = notes if isinstance(notes, str) else ""
    expected = form.get("updated_at")
    expected = expected if isinstance(expected, str) else None
    overwrite = bool(form.get("overwrite"))
    try:
        patterns.set_notes(conn, pid, notes, None if overwrite else expected)
    except NotFound:
        raise HTTPException(404) from None
    except ConflictError:
        row = _active_pattern(conn, pid)
        # htmx only swaps 2xx responses; the conflict is shown inside the form.
        return _notes_form(request, row, notes, expected, conflict=True,
                           status_code=200 if is_htmx(request) else 409)
    if is_htmx(request):
        return _notes_view(request, conn, pid)
    return _saved(pid, "saved")


# --- ZIP download (§6.2 "Stáhnout vše") ---------------------------------------------------------


def content_disposition(filename: str, disposition: str = "attachment") -> str:
    """``Content-Disposition`` with an ASCII fallback and the UTF-8 name (RFC 6266/5987)."""
    ascii_name = (unicodedata.normalize("NFKD", filename).encode("ascii", "ignore").decode()
                  .replace('"', "").replace("\\", "")) or "download"
    return f"{disposition}; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename, safe='')}"


@router.get("/patterns/{pid}/files.zip")
def download_zip(pid: int, conn: DbConn, config: AppConfig):
    row = patterns.get(conn, pid, include_deleted=True)
    if row is None:
        raise HTTPException(404)
    chunks = files_model.iter_zip(conn, config, pid)
    return StreamingResponse(chunks, media_type="application/zip", headers={
        "Content-Disposition": content_disposition(files_model.zip_filename(row["name"])),
    })
