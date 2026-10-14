"""Saving a pattern with everything attached to it in one transaction: fields, tags,
files (staged uploads, role/label/order, removals), sizes, size chart and cover.

Used by the add/edit form; bulk import builds a `PatternChanges` with fields, tags and
files only (the other parts default to "leave unchanged").
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field

from robeward import search, sizes, storage
from robeward.config import Config
from robeward.models import covers, files, patterns, tags
from robeward.models.common import ValidationError, write_transaction


@dataclass
class FileEntry:
    """A file in the form's list: `key` is "file:<id>" (existing) or "upload:<token>"."""

    key: str
    role: str | None = None
    label: str | None = None

    @property
    def file_id(self) -> int | None:
        kind, _, value = self.key.partition(":")
        return int(value) if kind == "file" and value.isdecimal() and len(value) < 19 else None

    @property
    def upload_id(self) -> str | None:
        kind, _, value = self.key.partition(":")
        return value if kind == "upload" else None


@dataclass
class PatternChanges:
    fields: patterns.PatternFields
    # kind -> refs (tag id or name to get-or-create); None leaves that kind unchanged.
    tags: dict[str, list[int | str]] | None = None
    # Ordered file list; None leaves files unchanged. Existing files not listed (and not
    # in remove_file_ids) are kept after the listed ones.
    files: list[FileEntry] | None = None
    remove_file_ids: list[int] = field(default_factory=list)
    size_ids: list[int] | None = None
    # {(size_id, measurement_type_id): cm}; rows for sizes not selected are dropped.
    chart: dict[tuple[int, int], float] | None = None
    # None leaves the cover unchanged; "auto" or "upload".
    cover_source: str | None = None
    cover_file_key: str | None = None  # auto cover from this file (FileEntry.key)
    cover_upload_id: str | None = None  # staged cover image token


def save_pattern(conn: sqlite3.Connection, config: Config, changes: PatternChanges,
                 pattern_id: int | None = None,
                 expected_updated_at: str | None = None) -> int:
    """Create (pattern_id=None) or update a pattern. Raises ConflictError when
    `expected_updated_at` doesn't match, NotFound, ValidationError, storage.StorageError.
    """
    with write_transaction(conn, config) as ft:
        if pattern_id is None:
            pattern_id = patterns.create_pattern(conn, changes.fields)
        else:
            patterns.require_pattern(conn, pattern_id)
            patterns.update_pattern(conn, pattern_id, changes.fields, expected_updated_at)

        if changes.tags is not None:
            for kind, refs in changes.tags.items():
                tags.set_pattern_tags(conn, pattern_id, kind,
                                      tags.resolve_tag_refs(conn, kind, refs))

        key_to_id = _apply_files(conn, ft, pattern_id, changes)

        if changes.size_ids is not None:
            sizes.set_pattern_sizes(conn, pattern_id, changes.size_ids)
        if changes.chart is not None:
            # Like unknown sizes, measurement types deleted or merged away while the form
            # was open are dropped rather than failing the save.
            selected = set(sizes.pattern_size_ids(conn, pattern_id))
            mtypes = {r[0] for r in conn.execute("SELECT id FROM measurement_types")}
            sizes.set_chart(conn, pattern_id, {k: v for k, v in changes.chart.items()
                                               if k[0] in selected and k[1] in mtypes})

        if changes.cover_source == "upload":
            if changes.cover_upload_id:
                covers.apply_staged_cover(conn, ft, pattern_id, changes.cover_upload_id)
            elif not storage.cover_path(config, pattern_id).is_file():
                raise ValidationError("no cover image", field="cover_image")
            else:
                conn.execute("UPDATE patterns SET cover_source = 'upload' WHERE id = ?",
                             (pattern_id,))
        elif changes.cover_source == "auto":
            covers.set_auto_cover(conn, ft, pattern_id, key_to_id.get(changes.cover_file_key))

        search.index_pattern(conn, pattern_id)
    return pattern_id


def _apply_files(conn: sqlite3.Connection, ft, pattern_id: int,
                 changes: PatternChanges) -> dict[str | None, int]:
    existing = {r["id"] for r in files.list_files(conn, pattern_id)}
    for fid in changes.remove_file_ids:
        if fid in existing:
            files.remove_file(conn, ft, fid, pattern_id)
            existing.discard(fid)
    key_to_id: dict[str | None, int] = {f"file:{fid}": fid for fid in existing}
    if changes.files is None:
        return key_to_id
    ordered: list[int] = []
    for entry in changes.files:
        if entry.file_id is not None:
            if entry.file_id not in existing:
                continue  # removed meanwhile or not this pattern's file
            files.update_file(conn, entry.file_id, role=entry.role, label=entry.label)
            ordered.append(entry.file_id)
        elif entry.upload_id:
            fid = files.add_file_from_staging(conn, ft, pattern_id, entry.upload_id,
                                              role=entry.role, label=entry.label)
            key_to_id[entry.key] = fid
            ordered.append(fid)
    files.reorder_files(conn, pattern_id, ordered)
    return key_to_id
