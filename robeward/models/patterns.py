"""Patterns: create, update, read, favorite, trash/restore/purge.

Queries exclude trashed patterns (deleted_at IS NOT NULL) unless asked otherwise.
"""

from __future__ import annotations

import sqlite3
from dataclasses import asdict, dataclass, fields
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from robeward import search, storage
from robeward.config import Config
from robeward.models.common import (
    ConflictError,
    NotFound,
    allocate_id,
    match_key,
    next_timestamp,
    now,
    write_transaction,
)


@dataclass
class PatternFields:
    """User-editable columns of `patterns` (SPEC §5.2), already parsed and validated."""

    name: str
    designer: str | None = None
    difficulty: int | None = None
    fabrics: str | None = None
    fabric_requirement: str | None = None
    fabric_width_cm: float | None = None
    fabric_length_max_m: float | None = None
    notions: str | None = None
    source_url: str | None = None
    purchase_date: str | None = None
    price: Decimal | None = None
    currency: str | None = None
    license: str | None = None
    is_made: bool = False
    rating: int | None = None
    is_favorite: bool = False
    notes: str | None = None

    def db_values(self) -> dict:
        values = asdict(self)
        for key in ("is_made", "is_favorite"):
            values[key] = int(bool(values[key]))
        if values["price"] is not None:
            values["price"] = str(values["price"])
        return values


FIELD_NAMES = [f.name for f in fields(PatternFields)]


def get_pattern(conn: sqlite3.Connection, pattern_id: int,
                include_deleted: bool = False) -> sqlite3.Row | None:
    sql = "SELECT * FROM patterns WHERE id = ?"
    if not include_deleted:
        sql += " AND deleted_at IS NULL"
    return conn.execute(sql, (pattern_id,)).fetchone()


def require_pattern(conn: sqlite3.Connection, pattern_id: int,
                    include_deleted: bool = False) -> sqlite3.Row:
    row = get_pattern(conn, pattern_id, include_deleted)
    if row is None:
        raise NotFound(pattern_id)
    return row


def list_patterns(conn: sqlite3.Connection, *, deleted: bool = False,
                  limit: int | None = None) -> list[sqlite3.Row]:
    """Active patterns (or trashed ones with deleted=True), most recently updated first."""
    sql = ("SELECT * FROM patterns WHERE deleted_at IS "
           + ("NOT NULL ORDER BY deleted_at DESC" if deleted else "NULL ORDER BY updated_at DESC")
           + ", id DESC")
    if limit:
        sql += f" LIMIT {int(limit)}"
    return conn.execute(sql).fetchall()


def create_pattern(conn: sqlite3.Connection, data: PatternFields) -> int:
    """Insert a pattern row (call inside a transaction; doesn't index it)."""
    values = data.db_values()
    ts = now()
    values.update(id=allocate_id(conn, "patterns"), created_at=ts, updated_at=ts)
    cols = list(values)
    conn.execute(
        f"INSERT INTO patterns ({', '.join(cols)}) VALUES ({', '.join(':' + c for c in cols)})",
        values)
    return values["id"]


def touch(conn: sqlite3.Connection, pattern_id: int,
          expected_updated_at: str | None = None) -> str:
    """Bump updated_at; with `expected_updated_at`, raise ConflictError if the pattern
    changed meanwhile. Returns the new value. Call inside a transaction."""
    row = conn.execute("SELECT updated_at FROM patterns WHERE id = ?", (pattern_id,)).fetchone()
    if row is None:
        raise NotFound(pattern_id)
    if expected_updated_at is not None and row[0] != expected_updated_at:
        raise ConflictError(pattern_id)
    ts = next_timestamp(row[0])
    conn.execute("UPDATE patterns SET updated_at = ? WHERE id = ?", (ts, pattern_id))
    return ts


def update_pattern(conn: sqlite3.Connection, pattern_id: int, data: PatternFields,
                   expected_updated_at: str | None = None) -> str:
    """Update the editable columns (call inside a transaction). Returns updated_at."""
    ts = touch(conn, pattern_id, expected_updated_at)
    values = data.db_values()
    assignments = ", ".join(f"{c} = :{c}" for c in values)
    conn.execute(f"UPDATE patterns SET {assignments} WHERE id = :id", {**values, "id": pattern_id})
    return ts


def set_favorite(conn: sqlite3.Connection, pattern_id: int,
                 value: bool | None = None) -> bool:
    """Set (or toggle, with value=None) the favorite flag; returns the new value."""
    with_tx = not conn.in_transaction
    if with_tx:
        conn.execute("BEGIN IMMEDIATE")
    try:
        row = require_pattern(conn, pattern_id)
        new = (not row["is_favorite"]) if value is None else bool(value)
        touch(conn, pattern_id)
        conn.execute("UPDATE patterns SET is_favorite = ? WHERE id = ?", (int(new), pattern_id))
    except BaseException:
        if with_tx:
            conn.execute("ROLLBACK")
        raise
    if with_tx:
        conn.execute("COMMIT")
    return new


def designers(conn: sqlite3.Connection, query: str = "", limit: int = 20) -> list[str]:
    """Distinct designers of active patterns matching the query (prefix matches first)."""
    key = match_key(query)
    rows = conn.execute("SELECT DISTINCT designer FROM patterns WHERE deleted_at IS NULL "
                        "AND designer IS NOT NULL ORDER BY designer COLLATE LOCALE").fetchall()
    starts, contains = [], []
    for (name,) in rows:
        k = match_key(name)
        if not key or k.startswith(key):
            starts.append(name)
        elif key in k:
            contains.append(name)
    return (starts + contains)[:limit]


# --- trash -------------------------------------------------------------------------------

def trash_pattern(conn: sqlite3.Connection, pattern_id: int) -> None:
    """Soft-delete: set deleted_at and drop it from the search index."""
    from robeward.db import transaction

    with transaction(conn):
        require_pattern(conn, pattern_id)
        conn.execute("UPDATE patterns SET deleted_at = ? WHERE id = ?", (now(), pattern_id))
        search.index_pattern(conn, pattern_id)


def restore_pattern(conn: sqlite3.Connection, pattern_id: int) -> None:
    from robeward.db import transaction

    with transaction(conn):
        require_pattern(conn, pattern_id, include_deleted=True)
        conn.execute("UPDATE patterns SET deleted_at = NULL WHERE id = ?", (pattern_id,))
        search.index_pattern(conn, pattern_id)


def purge_pattern(conn: sqlite3.Connection, config: Config, pattern_id: int) -> None:
    """Delete permanently: DB rows, library/<id>/ and the files' thumbnail cache.

    Only patterns in the trash can be purged (NotFound otherwise); this is checked in
    the transaction, so a pattern restored meanwhile (e.g. on another device while the
    trash is being emptied) is kept."""
    with write_transaction(conn, config) as ft:
        if require_pattern(conn, pattern_id, include_deleted=True)["deleted_at"] is None:
            raise NotFound(pattern_id)
        file_ids = [r[0] for r in conn.execute(
            "SELECT id FROM pattern_files WHERE pattern_id = ?", (pattern_id,))]
        conn.execute("UPDATE patterns SET cover_file_id = NULL WHERE id = ?", (pattern_id,))
        conn.execute("DELETE FROM patterns WHERE id = ?", (pattern_id,))
        search.remove_from_index(conn, pattern_id)
        ft.delete_after.append(storage.pattern_dir(config, pattern_id))
        ft.thumbs_after.extend(file_ids)


def purge_trash(conn: sqlite3.Connection, config: Config,
                older_than_days: int | None = None) -> int:
    """Permanently delete trashed patterns (all, or those trashed more than
    `older_than_days` days ago). Each pattern is purged in its own transaction.
    Returns the number purged."""
    sql = "SELECT id FROM patterns WHERE deleted_at IS NOT NULL"
    args: list = []
    if older_than_days is not None:
        cutoff = (datetime.now(UTC) - timedelta(days=older_than_days)).isoformat(
            timespec="seconds")
        sql += " AND deleted_at < ?"
        args.append(cutoff)
    purged = 0
    for pid in [r[0] for r in conn.execute(sql, args)]:
        try:
            purge_pattern(conn, config, pid)
        except NotFound:  # restored (or purged) meanwhile
            continue
        purged += 1
    return purged
