"""The add/edit pattern form: raw form state, validation into `PatternChanges`, and the
template context (including the JSON blob read by the Alpine components).

The state holds what the user typed (strings), so a form with errors is re-rendered
exactly as submitted.
"""

from __future__ import annotations

import datetime as dt
import re
import sqlite3
from dataclasses import dataclass, field
from decimal import Decimal

from babel.numbers import format_decimal, list_currencies
from starlette.datastructures import FormData

from robeward import i18n, pdf, sizes, storage, vocab
from robeward.config import Config
from robeward.i18n import _, ngettext
from robeward.models import files as files_model
from robeward.models import patterns as patterns_model
from robeward.models import tags as tags_model
from robeward.models.editor import FileEntry, PatternChanges

TAG_FIELDS = {"garment_type": "tags_garment_type", "audience": "tags_audience",
              "general": "tags_general"}
TEXT_FIELDS = ["name", "designer", "fabrics", "fabric_requirement", "notions", "source_url",
               "purchase_date", "license", "notes", "currency", "price", "difficulty",
               "rating", "fabric_width_cm", "fabric_length_max_m"]
CHECKBOX_FIELDS = ["is_made", "is_favorite"]
MAX_LEN = {"name": 200, "designer": 200, "fabrics": 2000, "fabric_requirement": 500,
           "notions": 2000, "source_url": 2000, "license": 200, "notes": 100_000}
_CHART_KEY = re.compile(r"chart-(\d+)-(\d+)")
MAX_CHART_CM = 500
MAX_ID = 2**63 - 1  # SQLite INTEGER


@dataclass
class FormState:
    values: dict[str, str] = field(default_factory=dict)
    tags: dict[str, list[dict]] = field(default_factory=dict)  # kind -> [{value, name}]
    size_ids: list[int] = field(default_factory=list)
    chart: dict[str, str] = field(default_factory=dict)  # "size-mtype" -> raw text
    chart_columns: list[int] = field(default_factory=list)
    files: list[dict] = field(default_factory=list)  # [{key, role, label}]
    removed_file_ids: list[int] = field(default_factory=list)
    cover_source: str = "auto"
    cover_file_key: str = ""
    cover_upload_id: str = ""
    updated_at: str = ""


def input_number(value) -> str:
    """A stored number as an input value in the active locale (no grouping)."""
    if value is None or value == "":
        return ""
    return format_decimal(Decimal(str(value)), format="0.###", locale=i18n.babel_locale())


def _ints(values) -> list[int]:
    out = []
    for v in values:
        if isinstance(v, str) and v.isdecimal() and int(v) <= MAX_ID and int(v) not in out:
            out.append(int(v))
    return out


# --- building the state ------------------------------------------------------------------

def empty_state(config: Config) -> FormState:
    state = FormState(values={k: "" for k in TEXT_FIELDS + CHECKBOX_FIELDS})
    state.values["currency"] = config.currency
    state.tags = {kind: [] for kind in TAG_FIELDS}
    return state


def state_from_pattern(conn: sqlite3.Connection, pattern) -> FormState:
    pid = pattern["id"]
    values = {}
    for name in TEXT_FIELDS:
        v = pattern[name]
        if name in ("price", "fabric_width_cm", "fabric_length_max_m"):
            values[name] = input_number(v)
        else:
            values[name] = "" if v is None else str(v)
    for name in CHECKBOX_FIELDS:
        values[name] = "1" if pattern[name] else ""
    ptags = tags_model.pattern_tags(conn, pid)
    chart = sizes.get_chart(conn, pid)
    return FormState(
        values=values,
        tags={kind: [{"value": f"id:{t['id']}", "name": t["display_name"]} for t in ptags[kind]]
              for kind in TAG_FIELDS},
        size_ids=sizes.pattern_size_ids(conn, pid),
        chart={f"{s}-{m}": input_number(v) for (s, m), v in chart.items()},
        chart_columns=[m["id"] for m in sizes.chart_columns(conn, pid)],
        files=[{"key": f"file:{r['id']}", "role": r["role"], "label": r["label"] or ""}
               for r in files_model.list_files(conn, pid)],
        cover_source=pattern["cover_source"],
        cover_file_key=f"file:{pattern['cover_file_id']}" if pattern["cover_file_id"] else "",
        updated_at=pattern["updated_at"],
    )


def state_from_form(conn: sqlite3.Connection, form: FormData) -> FormState:
    def text(name: str) -> str:
        v = form.get(name, "")
        return v if isinstance(v, str) else ""

    values = {name: text(name) for name in TEXT_FIELDS}
    for name in CHECKBOX_FIELDS:
        values[name] = "1" if text(name) else ""
    tag_state = {}
    for kind, fname in TAG_FIELDS.items():
        entries = []
        for raw in form.getlist(fname):
            if not isinstance(raw, str):
                continue
            entry = _tag_entry(conn, kind, raw)
            if entry and entry["value"] not in {e["value"] for e in entries}:
                entries.append(entry)
        tag_state[kind] = entries
    chart = {}
    for key, value in form.multi_items():
        m = _CHART_KEY.fullmatch(key)
        if m and isinstance(value, str) and value.strip():
            chart[f"{m[1]}-{m[2]}"] = value.strip()
    files = []
    for key in form.getlist("file_key"):
        if not isinstance(key, str) or not re.fullmatch(r"(file:\d+|upload:[A-Za-z0-9_-]+)", key):
            continue
        if key in {f["key"] for f in files}:
            continue
        files.append({"key": key, "role": text(f"file_role:{key}"),
                      "label": text(f"file_label:{key}")})
    return FormState(
        values=values, tags=tag_state,
        size_ids=_ints(form.getlist("size")),
        chart=chart,
        chart_columns=_ints(form.getlist("chart_col")),
        files=files,
        removed_file_ids=_ints(form.getlist("remove_file")),
        cover_source="upload" if text("cover_source") == "upload" else "auto",
        cover_file_key=text("cover_file_key"),
        cover_upload_id=text("cover_upload_id"),
        updated_at=text("updated_at"),
    )


def _tag_entry(conn: sqlite3.Connection, kind: str, raw: str) -> dict | None:
    prefix, _sep, rest = raw.partition(":")
    if prefix == "id" and rest.isdecimal() and int(rest) <= MAX_ID:
        tag = tags_model.get_tag(conn, int(rest))
        if tag and tag["kind"] == kind:
            return {"value": raw, "name": tag["display_name"]}
        return None
    if prefix == "new":
        name = " ".join(rest.split())
        if name:
            return {"value": f"new:{name}", "name": name}
    return None


# --- validation --------------------------------------------------------------------------

def _decimal(errors: dict, name: str, raw: str, *, minimum: Decimal | None = None,
             maximum: Decimal | None = None, positive: bool = False) -> Decimal | None:
    try:
        value = i18n.parse_decimal_input(raw)
    except ValueError:
        errors[name] = _("Enter a number, e.g. %(example)s.") % {
            "example": input_number(Decimal("1.5"))}
        return None
    if value is None:
        return None
    if (positive and value <= 0) or (minimum is not None and value < minimum) or (
            maximum is not None and value > maximum):
        errors[name] = _("This value is out of range.")
        return None
    return value


def _choice_int(errors: dict, name: str, raw: str, lo: int, hi: int) -> int | None:
    if not raw:
        return None
    if raw.isdecimal() and lo <= int(raw) <= hi:
        return int(raw)
    errors[name] = _("Choose a value between %(min)s and %(max)s.") % {"min": lo, "max": hi}
    return None


def validate(conn: sqlite3.Connection, config: Config, state: FormState,
             pattern_id: int | None = None) -> tuple[PatternChanges | None, dict[str, str]]:
    """Check the state; returns (changes, {}) or (None, {field: message})."""
    errors: dict[str, str] = {}
    v = {k: (state.values.get(k) or "").strip() for k in TEXT_FIELDS}
    v["notes"] = (state.values.get("notes") or "").strip()

    if not v["name"]:
        errors["name"] = _("Enter a name.")
    for name, limit in MAX_LEN.items():
        if len(v[name]) > limit and name not in errors:
            errors[name] = _("This is too long (at most %(max)s characters).") % {"max": limit}

    difficulty = _choice_int(errors, "difficulty", v["difficulty"], 1, 5)
    rating = _choice_int(errors, "rating", v["rating"], 1, 5)
    width = _decimal(errors, "fabric_width_cm", v["fabric_width_cm"], positive=True,
                     maximum=Decimal(1000))
    length = _decimal(errors, "fabric_length_max_m", v["fabric_length_max_m"], positive=True,
                      maximum=Decimal(1000))
    price = _decimal(errors, "price", v["price"], minimum=Decimal(0), maximum=Decimal(10**9))

    currency = v["currency"].upper()
    if currency and currency not in list_currencies():
        errors["currency"] = _("Enter a three-letter currency code, e.g. EUR.")
    if price is not None and not currency:
        currency = config.currency

    purchase_date = v["purchase_date"]
    if purchase_date:
        try:
            purchase_date = dt.date.fromisoformat(purchase_date).isoformat()
        except ValueError:
            errors["purchase_date"] = _("Enter a valid date.")

    url = v["source_url"]
    if url and not re.match(r"https?://[^\s/]+", url, re.IGNORECASE):
        errors["source_url"] = _("Enter a web address starting with http:// or https://.")

    for kind, entries in state.tags.items():
        for entry in entries:
            if len(entry["name"]) > tags_model.MAX_TAG_LEN:
                errors[TAG_FIELDS[kind]] = _("A tag name is too long.")

    # Size chart: only rows of selected sizes count; cells must be positive numbers (cm).
    selected = set(state.size_ids)
    chart: dict[tuple[int, int], float] = {}
    bad_cells = []
    for key, raw in state.chart.items():
        size_id, mtype_id = (int(x) for x in key.split("-"))
        if size_id not in selected or mtype_id > MAX_ID:
            continue
        try:
            value = i18n.parse_decimal_input(raw)
        except ValueError:
            value = None
            bad_cells.append(key)
        else:
            if value is not None and not (0 < value <= MAX_CHART_CM):
                bad_cells.append(key)
            elif value is not None:
                chart[(size_id, mtype_id)] = float(value)
    if bad_cells:
        errors["chart"] = _("Some size chart values aren't valid measurements in cm.")
        errors["chart_cells"] = " ".join(bad_cells)

    file_entries = []
    for f in state.files:
        role = f["role"] if f["role"] in files_model.ROLES else None
        if len(f["label"]) > files_model.MAX_LABEL_LEN:
            errors["files"] = _("A file label is too long.")
        entry = FileEntry(key=f["key"], role=role, label=f["label"])
        if entry.upload_id:
            try:
                files_model.staged_pdf_info(config, entry.upload_id)
            except storage.StorageError:
                errors["files"] = _("An uploaded file has expired. Please upload it again.")
                continue
        file_entries.append(entry)

    if state.cover_source == "upload" and not state.cover_upload_id and not (
            pattern_id and storage.cover_path(config, pattern_id).is_file()):
        errors["cover_image"] = _("Choose an image to upload.")

    if errors:
        return None, errors
    fields = patterns_model.PatternFields(
        name=v["name"], designer=v["designer"] or None, difficulty=difficulty,
        fabrics=v["fabrics"] or None, fabric_requirement=v["fabric_requirement"] or None,
        fabric_width_cm=float(width) if width is not None else None,
        fabric_length_max_m=float(length) if length is not None else None,
        notions=v["notions"] or None, source_url=url or None,
        purchase_date=purchase_date or None, price=price, currency=currency or None,
        license=v["license"] or None, is_made=bool(state.values.get("is_made")),
        rating=rating, is_favorite=bool(state.values.get("is_favorite")),
        notes=v["notes"] or None)
    tag_refs: dict[str, list[int | str]] = {}
    for kind, entries in state.tags.items():
        refs: list[int | str] = []
        for e in entries:
            prefix, _sep, rest = e["value"].partition(":")
            refs.append(int(rest) if prefix == "id" else rest)
        tag_refs[kind] = refs
    changes = PatternChanges(
        fields=fields, tags=tag_refs, files=file_entries,
        remove_file_ids=state.removed_file_ids, size_ids=state.size_ids, chart=chart,
        cover_source=state.cover_source, cover_file_key=state.cover_file_key or None,
        cover_upload_id=state.cover_upload_id or None)
    return changes, {}


# --- template context ----------------------------------------------------------------------

def file_details(page_count, width_mm, height_mm, size_bytes) -> str:
    """"12 pages · A4 · 3.4 MB"."""
    parts = []
    if page_count:
        parts.append(ngettext("%(num)s page", "%(num)s pages", page_count) % {
            "num": i18n.format_number(page_count)})
    paper = pdf.paper_size_name(width_mm, height_mm)
    if paper:
        parts.append(paper)
    if size_bytes is not None:
        parts.append(i18n.format_filesize(size_bytes))
    return " · ".join(parts)


def staged_file_json(conn: sqlite3.Connection, meta: dict) -> dict:
    """A staged upload as shown in the form's file list (also the /uploads response)."""
    return {
        "key": f"upload:{meta['upload_id']}",
        "upload_id": meta["upload_id"],
        "id": None,
        "name": meta["original_filename"],
        "role": meta.get("suggested_role") or "other",
        "label": "",
        "details": file_details(meta.get("page_count"), meta.get("page_width_mm"),
                                meta.get("page_height_mm"), meta.get("size_bytes")),
        "suggested_name": meta.get("suggested_name") or "",
        "page_count": meta.get("page_count"),
        "page_width_mm": meta.get("page_width_mm"),
        "page_height_mm": meta.get("page_height_mm"),
        "paper_size": pdf.paper_size_name(meta.get("page_width_mm"), meta.get("page_height_mm")),
        "size_bytes": meta.get("size_bytes"),
        "sha256": meta.get("sha256"),
        "duplicates": [{"pattern_id": d["pattern_id"], "pattern_name": d["pattern_name"],
                        "in_trash": bool(d["in_trash"])}
                       for d in files_model.find_duplicates(conn, meta.get("sha256", ""))],
    }


def _file_rows(conn: sqlite3.Connection, config: Config, state: FormState,
               pattern_id: int | None) -> list[dict]:
    existing = {r["id"]: r for r in files_model.list_files(conn, pattern_id)} if pattern_id else {}
    rows = []
    listed = set()
    for f in state.files:
        entry = FileEntry(f["key"])
        if entry.file_id is not None:
            r = existing.get(entry.file_id)
            if r is None:
                continue
            row = {"key": f["key"], "id": r["id"], "upload_id": None,
                   "name": r["original_filename"],
                   "details": file_details(r["page_count"], r["page_width_mm"],
                                           r["page_height_mm"], r["size_bytes"]),
                   "duplicates": []}
            listed.add(r["id"])
        else:
            try:
                meta = files_model.staged_pdf_info(config, entry.upload_id or "")
            except storage.StorageError:
                continue
            row = staged_file_json(conn, meta)
        row["role"] = f["role"] if f["role"] in files_model.ROLES else row.get("role", "other")
        row["label"] = f["label"]
        rows.append(row)
    # Existing files missing from a submitted list (and not removed) stay visible.
    for fid, r in existing.items():
        if fid not in listed and fid not in state.removed_file_ids:
            rows.append({"key": f"file:{fid}", "id": fid, "upload_id": None,
                         "name": r["original_filename"], "role": r["role"],
                         "label": r["label"] or "",
                         "details": file_details(r["page_count"], r["page_width_mm"],
                                                 r["page_height_mm"], r["size_bytes"]),
                         "duplicates": []})
    return rows


def template_context(conn: sqlite3.Connection, config: Config, state: FormState,
                     errors: dict[str, str] | None = None, pattern=None) -> dict:
    pattern_id = pattern["id"] if pattern is not None else None
    systems = sizes.list_systems(conn)
    selected = set(state.size_ids)
    # Hidden systems stay visible in the picker if the pattern uses one of their sizes.
    shown_ids = {s["id"] for s in systems}
    for s in sizes.list_systems(conn, include_hidden=True):
        if s["id"] not in shown_ids and any(z["id"] in selected for z in s["sizes"]):
            systems.append(s)
    used = {int(k.split("-")[1]) for k in state.chart}
    # Hidden measurement types stay available if the pattern's chart uses them.
    mtypes = [m for m in sizes.list_measurement_types(conn, include_hidden=True)
              if not m["is_hidden"] or m["id"] in used or m["id"] in state.chart_columns]
    columns = state.chart_columns
    if not columns:
        columns = [m["id"] for m in mtypes if m["id"] in used]
    defaults = sizes.default_chart_columns(conn, [])
    height = [m["id"] for m in mtypes if m["slug"] == "height"]
    errors = errors or {}
    form_data = {
        "tags": state.tags,
        "systems": [{"id": s["id"], "slug": s["slug"], "name": s["display_name"],
                     "sizes": [{"id": z["id"], "label": z["label"]} for z in s["sizes"]]}
                    for s in systems],
        "measurement_types": [{"id": m["id"], "name": m["display_name"]} for m in mtypes],
        "selected_sizes": state.size_ids,
        "chart": state.chart,
        "chart_columns": columns,
        "default_columns": defaults,
        "height_column": height[0] if height else None,
        "chart_errors": errors.get("chart_cells", "").split(),
        "files": _file_rows(conn, config, state, pattern_id),
        "removed_files": state.removed_file_ids,
        "roles": [{"value": r, "label": vocab.display_name("file_role", r, None)}
                  for r in files_model.ROLES],
        "cover": {"source": state.cover_source, "file_key": state.cover_file_key},
    }
    has_uploaded_cover = bool(pattern_id and storage.cover_path(config, pattern_id).is_file())
    return {
        "state": state,
        "v": state.values,
        "errors": errors,
        "pattern": pattern,
        "form_data": form_data,
        "designers": patterns_model.designers(conn, limit=500),
        "currencies": sorted(list_currencies()),
        "has_uploaded_cover": has_uploaded_cover,
        "tag_fields": TAG_FIELDS,
    }
