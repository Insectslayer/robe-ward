"""SQLite connection handling, migrations and the locale-aware collation."""

from __future__ import annotations

import sqlite3
import unicodedata
from collections.abc import Iterator
from contextlib import contextmanager
from importlib import resources
from pathlib import Path

COLLATION = "LOCALE"


def sort_key(text: str | None) -> str:
    """Case- and diacritic-insensitive sort key (casefold + strip combining marks)."""
    if text is None:
        return ""
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    base = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    # Tie-break on the original text so ordering is stable and deterministic.
    return base + "\x00" + text


def _collate(a: str, b: str) -> int:
    ka, kb = sort_key(a), sort_key(b)
    return (ka > kb) - (ka < kb)


def connect(path: Path | str) -> sqlite3.Connection:
    """Open a connection in autocommit mode; use `transaction()` for writes."""
    conn = sqlite3.connect(path, autocommit=True, check_same_thread=False, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.create_collation(COLLATION, _collate)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 10000")
    if str(path) != ":memory:":
        conn.execute("PRAGMA journal_mode = WAL")
    return conn


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """BEGIN IMMEDIATE … COMMIT, rolling back on any exception."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


def _migrations() -> list[tuple[int, str, str]]:
    out = []
    for entry in resources.files("robeward.migrations").iterdir():
        name = entry.name
        if name.endswith(".sql") and name[:4].isdigit():
            out.append((int(name[:4]), name, entry.read_text(encoding="utf-8")))
    return sorted(out)


def migrate(conn: sqlite3.Connection) -> int:
    """Apply pending migrations; returns the resulting schema version."""
    current = conn.execute("PRAGMA user_version").fetchone()[0]
    for version, name, sql in _migrations():
        if version <= current:
            continue
        try:
            conn.executescript(f"BEGIN;\n{sql}\nPRAGMA user_version = {version};\nCOMMIT;")
        except Exception as exc:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise RuntimeError(f"Migration {name} failed: {exc}") from exc
        current = version
    return current


def init_db(path: Path | str) -> sqlite3.Connection:
    """Connect, migrate and seed built-in vocabularies."""
    from robeward import seeds

    conn = connect(path)
    migrate(conn)
    seeds.apply(conn)
    return conn
