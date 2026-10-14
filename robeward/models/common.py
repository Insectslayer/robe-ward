"""Shared helpers for the domain layer: timestamps, errors, name matching and a
transaction that keeps the filesystem consistent with the database."""

from __future__ import annotations

import contextlib
import shutil
import sqlite3
import unicodedata
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

from robeward import storage
from robeward.config import Config
from robeward.db import transaction


class NotFound(LookupError):
    pass


class ConflictError(Exception):
    """The row changed since the client loaded it (optimistic concurrency)."""


class ValidationError(ValueError):
    """Domain rule violated. `field` names the form field when known."""

    def __init__(self, message: str, field: str | None = None):
        super().__init__(message)
        self.message = message
        self.field = field


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def next_timestamp(previous: str | None) -> str:
    """Current time, but strictly later than `previous` (timestamps have one-second
    resolution and `updated_at` doubles as a version for optimistic concurrency)."""
    current = now()
    if previous and current <= previous:
        try:
            prev = datetime.fromisoformat(previous)
        except ValueError:
            return current
        return (prev + timedelta(seconds=1)).isoformat(timespec="seconds")
    return current


def match_key(text: str | None) -> str:
    """Key for case- and diacritic-insensitive name comparison (like db.sort_key, without
    the tie-breaker), with whitespace collapsed."""
    if not text:
        return ""
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    base = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return " ".join(base.split())


def clean_text(value: str | None) -> str | None:
    """Strip; empty → None."""
    if value is None:
        return None
    value = value.strip()
    return value or None


def placeholders(values) -> str:
    return ",".join("?" * len(values))


_ID_TABLES = ("patterns", "pattern_files")


def allocate_id(conn: sqlite3.Connection, table: str) -> int:
    """A new row id for `table` that was never used before (call inside a transaction).

    SQLite reuses the highest rowid after that row is deleted, but ids of patterns and
    files must stay unique over time: they name library directories, thumbnail cache
    entries and URLs that browsers cache (`/files/<id>/pages/…` is immutable). The
    highest id handed out is kept in app_meta."""
    if table not in _ID_TABLES:
        raise ValueError(table)
    key = f"last_id:{table}"
    row = conn.execute("SELECT value FROM app_meta WHERE key = ?", (key,)).fetchone()
    last = int(row[0]) if row and str(row[0]).isdecimal() else 0
    current = conn.execute(f"SELECT coalesce(max(id), 0) FROM {table}").fetchone()[0]
    new = max(last, current) + 1
    conn.execute("INSERT INTO app_meta (key, value) VALUES (?, ?) "
                 "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, str(new)))
    return new


class FileTxn:
    """Filesystem side of a write transaction.

    - `created`: files written during the transaction; removed if it rolls back.
    - `delete_after`: files/dirs to remove once the transaction has committed.
    - `copy_after`: (src, dest) pairs copied atomically once committed (replacing files
      that must survive a rollback, e.g. the cover image).
    - `staging_after`: staging tokens to discard once committed.
    """

    def __init__(self, config: Config):
        self.config = config
        self.created: list[Path] = []
        self.delete_after: list[Path] = []
        self.copy_after: list[tuple[Path, Path]] = []
        self.staging_after: list[str] = []
        self.thumbs_after: list[int] = []

    def rollback(self) -> None:
        for path in reversed(self.created):
            with contextlib.suppress(OSError):
                path.unlink(missing_ok=True)

    def commit(self) -> None:
        for src, dest in self.copy_after:
            storage.atomic_copy(src, dest)
        for path in self.delete_after:
            with contextlib.suppress(OSError):
                if path.is_dir():
                    shutil.rmtree(path, ignore_errors=True)
                else:
                    path.unlink(missing_ok=True)
        for token in self.staging_after:
            storage.discard_staged(self.config, token)
        storage.remove_thumbs(self.config, self.thumbs_after)


@contextmanager
def write_transaction(conn: sqlite3.Connection, config: Config) -> Iterator[FileTxn]:
    """`transaction(conn)` plus a FileTxn: DB rows are written first, files copied, then
    commit; on any failure files written so far are removed and the DB rolled back."""
    ft = FileTxn(config)
    try:
        with transaction(conn):
            yield ft
    except BaseException:
        ft.rollback()
        raise
    ft.commit()
