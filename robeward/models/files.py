"""Pattern files: staging uploads, adding them to a pattern, role/label/order, removal."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from pathlib import Path
from typing import IO

from robeward import importer, pdf, storage
from robeward.config import Config
from robeward.models.common import (
    FileTxn,
    NotFound,
    ValidationError,
    allocate_id,
    clean_text,
    now,
)

ROLES = ("instructions", "print", "copyshop", "projector", "other")
MAX_LABEL_LEN = 120


# --- staging -----------------------------------------------------------------------------

def stage_pdf(config: Config, stream: IO[bytes], filename: str) -> dict:
    """Store an uploaded PDF in staging, validate and inspect it, and record the result
    in the sidecar. Returns the metadata (see `staged_pdf_info`).

    Raises storage.UploadTooLarge or pdf.InvalidPdf (the staging dir is removed)."""
    token, path, _size, _digest = storage.stage_stream(config, stream, filename, kind="pdf")
    try:
        info = pdf.inspect(path)
    except pdf.InvalidPdf:
        storage.discard_staged(config, token)
        raise
    meta = storage.read_meta(config, token)
    meta.update(page_count=info.page_count, page_width_mm=info.page_width_mm,
                page_height_mm=info.page_height_mm,
                suggested_role=importer.suggest_role(filename, info.page_width_mm,
                                                     info.page_height_mm),
                suggested_name=importer.name_from_filename(filename))
    storage.write_meta(config, token, meta)
    meta["upload_id"] = token
    return meta


def staged_pdf_info(config: Config, token: str) -> dict:
    """Sidecar metadata of a staged PDF: upload_id, original_filename, size_bytes, sha256,
    page_count, page_width_mm, page_height_mm, suggested_role, suggested_name.
    Raises storage.StorageError if missing."""
    meta = storage.read_meta(config, token)
    if meta.get("kind") != "pdf":
        raise storage.StorageError("not a staged PDF")
    meta["upload_id"] = token
    return meta


def find_duplicates(conn: sqlite3.Connection, sha256: str,
                    exclude_pattern_id: int | None = None) -> list[dict]:
    """Library files with the same hash (including ones in trashed patterns, marked
    `in_trash`), one per pattern."""
    rows = conn.execute(
        "SELECT f.id AS file_id, f.original_filename, p.id AS pattern_id, p.name AS pattern_name,"
        " p.deleted_at IS NOT NULL AS in_trash FROM pattern_files f "
        "JOIN patterns p ON p.id = f.pattern_id WHERE f.sha256 = ? ORDER BY f.id",
        (sha256,)).fetchall()
    out: dict[int, dict] = {}
    for r in rows:
        if r["pattern_id"] != exclude_pattern_id:
            out.setdefault(r["pattern_id"], dict(r))
    return list(out.values())


# --- queries -----------------------------------------------------------------------------

def list_files(conn: sqlite3.Connection, pattern_id: int) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM pattern_files WHERE pattern_id = ? "
                        "ORDER BY sort_order, id", (pattern_id,)).fetchall()


def get_file(conn: sqlite3.Connection, file_id: int,
             include_deleted: bool = False) -> sqlite3.Row | None:
    """A file row (plus pattern_name), None if missing or its pattern is in the trash."""
    sql = ("SELECT f.*, p.name AS pattern_name, p.deleted_at AS pattern_deleted_at "
           "FROM pattern_files f JOIN patterns p ON p.id = f.pattern_id WHERE f.id = ?")
    if not include_deleted:
        sql += " AND p.deleted_at IS NULL"
    return conn.execute(sql, (file_id,)).fetchone()


def file_path(config: Config, row) -> Path:
    return storage.library_file(config, row["stored_path"])


# --- mutations (call inside models.common.write_transaction) -------------------------------

def _check_role(role: str) -> str:
    if role not in ROLES:
        raise ValidationError(f"invalid role {role!r}", field="role")
    return role


def _clean_label(label: str | None) -> str | None:
    label = clean_text(label)
    if label and len(label) > MAX_LABEL_LEN:
        raise ValidationError("label too long", field="label")
    return label


def add_file_from_staging(conn: sqlite3.Connection, ft: FileTxn, pattern_id: int, token: str,
                          role: str | None = None, label: str | None = None,
                          sort_order: int | None = None) -> int:
    """Insert a pattern_files row for a staged PDF and copy it into the library.

    The staging dir is discarded after commit; the copy is removed on rollback."""
    config = ft.config
    meta = staged_pdf_info(config, token)
    src = storage.staged_file(config, token)
    if sort_order is None:
        sort_order = conn.execute("SELECT coalesce(max(sort_order), -1) + 1 FROM pattern_files "
                                  "WHERE pattern_id = ?", (pattern_id,)).fetchone()[0]
    original = meta["original_filename"] or "pattern.pdf"
    file_id = allocate_id(conn, "pattern_files")
    conn.execute(
        "INSERT INTO pattern_files (id, pattern_id, role, label, original_filename, stored_path, "
        "sha256, size_bytes, page_count, page_width_mm, page_height_mm, sort_order, added_at) "
        "VALUES (?, ?, ?, ?, ?, '', ?, ?, ?, ?, ?, ?, ?)",
        (file_id, pattern_id, _check_role(role or meta.get("suggested_role") or "other"),
         _clean_label(label), original, meta["sha256"], meta["size_bytes"],
         meta["page_count"], meta.get("page_width_mm"), meta.get("page_height_mm"),
         sort_order, now()))
    rel = storage.relative_stored_path(pattern_id, file_id, original)
    conn.execute("UPDATE pattern_files SET stored_path = ? WHERE id = ?", (rel, file_id))
    dest = storage.library_file(config, rel)
    ft.created.append(dest)
    storage.atomic_copy(src, dest)
    ft.staging_after.append(token)
    return file_id


def update_file(conn: sqlite3.Connection, file_id: int, *, role: str | None = None,
                label: str | None = None, sort_order: int | None = None) -> None:
    """Change role, label (empty string clears it) and/or sort order."""
    if conn.execute("SELECT 1 FROM pattern_files WHERE id = ?", (file_id,)).fetchone() is None:
        raise NotFound(file_id)
    if role is not None:
        conn.execute("UPDATE pattern_files SET role = ? WHERE id = ?", (_check_role(role), file_id))
    if label is not None:
        conn.execute("UPDATE pattern_files SET label = ? WHERE id = ?",
                     (_clean_label(label), file_id))
    if sort_order is not None:
        conn.execute("UPDATE pattern_files SET sort_order = ? WHERE id = ?", (sort_order, file_id))


def reorder_files(conn: sqlite3.Connection, pattern_id: int, ordered_ids: Iterable[int]) -> None:
    """Set sort_order following `ordered_ids`; files not listed keep their relative order
    after them."""
    ordered = list(ordered_ids)
    rest = [r["id"] for r in list_files(conn, pattern_id) if r["id"] not in ordered]
    for i, fid in enumerate(ordered + rest):
        conn.execute("UPDATE pattern_files SET sort_order = ? WHERE id = ? AND pattern_id = ?",
                     (i, fid, pattern_id))


def remove_file(conn: sqlite3.Connection, ft: FileTxn, file_id: int,
                pattern_id: int | None = None) -> None:
    """Delete the row; the stored file and its thumbnails are removed after commit."""
    row = conn.execute("SELECT * FROM pattern_files WHERE id = ?", (file_id,)).fetchone()
    if row is None or (pattern_id is not None and row["pattern_id"] != pattern_id):
        raise NotFound(file_id)
    conn.execute("UPDATE patterns SET cover_file_id = NULL WHERE cover_file_id = ?", (file_id,))
    conn.execute("DELETE FROM pattern_files WHERE id = ?", (file_id,))
    ft.delete_after.append(storage.library_file(ft.config, row["stored_path"]))
    ft.thumbs_after.append(file_id)
