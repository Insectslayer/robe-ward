"""Full-text index maintenance (patterns_fts, rowid = patterns.id).

`index_pattern` is called after every save; it writes the pattern's text columns and
the display names of its tags in the *index locale*. Trashed patterns are removed from
the index. The index locale is the configured language, or the first available locale
with language = "auto" (SPEC §5.3); it's stored in app_meta, and a change triggers a
full rebuild at startup (`sync_index_locale`).

Query building (FTS queries, multi-locale vocabulary matching) is added by the library
milestone.
"""

from __future__ import annotations

import sqlite3

from robeward import i18n, vocab
from robeward.config import Config

META_KEY = "fts_locale"


def configured_index_locale(config: Config) -> str:
    available = i18n.available_locales()
    if config.language and config.language != "auto" and config.language in available:
        return config.language
    return available[0]


def index_locale(conn: sqlite3.Connection) -> str:
    row = conn.execute("SELECT value FROM app_meta WHERE key = ?", (META_KEY,)).fetchone()
    if row and row[0] in i18n.available_locales():
        return row[0]
    return i18n.available_locales()[0]


def _tag_names(conn: sqlite3.Connection, pattern_id: int) -> str:
    rows = conn.execute("SELECT t.kind, t.slug, t.name FROM pattern_tags pt "
                        "JOIN tags t ON t.id = pt.tag_id WHERE pt.pattern_id = ? "
                        "ORDER BY t.kind, t.id", (pattern_id,)).fetchall()
    return " ".join(vocab.display_name(r["kind"], r["slug"], r["name"]) for r in rows)


def remove_from_index(conn: sqlite3.Connection, pattern_id: int) -> None:
    conn.execute("DELETE FROM patterns_fts WHERE rowid = ?", (pattern_id,))


def index_pattern(conn: sqlite3.Connection, pattern_id: int, locale: str | None = None) -> None:
    """(Re)write the index row of one pattern; removes it if missing or trashed."""
    remove_from_index(conn, pattern_id)
    row = conn.execute("SELECT * FROM patterns WHERE id = ? AND deleted_at IS NULL",
                       (pattern_id,)).fetchone()
    if row is None:
        return
    with i18n.use_locale(locale or index_locale(conn)):
        tag_names = _tag_names(conn, pattern_id)
    conn.execute(
        "INSERT INTO patterns_fts (rowid, name, designer, fabrics, notions, notes, tag_names) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (pattern_id, row["name"], row["designer"] or "", row["fabrics"] or "",
         row["notions"] or "", row["notes"] or "", tag_names))


def reindex_all(conn: sqlite3.Connection, locale: str | None = None) -> int:
    """Rebuild the whole index; returns the number of indexed patterns."""
    locale = locale or index_locale(conn)
    ids = [r[0] for r in conn.execute("SELECT id FROM patterns WHERE deleted_at IS NULL")]
    own_tx = not conn.in_transaction
    if own_tx:
        conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute("DELETE FROM patterns_fts")
        for pid in ids:
            index_pattern(conn, pid, locale)
    except BaseException:
        if own_tx:
            conn.execute("ROLLBACK")
        raise
    if own_tx:
        conn.execute("COMMIT")
    return len(ids)


def sync_index_locale(conn: sqlite3.Connection, config: Config) -> bool:
    """Rebuild the index if the index locale changed since it was built. Returns True if
    it was rebuilt."""
    wanted = configured_index_locale(config)
    row = conn.execute("SELECT value FROM app_meta WHERE key = ?", (META_KEY,)).fetchone()
    if row and row[0] == wanted:
        return False
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute("INSERT INTO app_meta (key, value) VALUES (?, ?) "
                     "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (META_KEY, wanted))
        reindex_all(conn, wanted)
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")
    return True
