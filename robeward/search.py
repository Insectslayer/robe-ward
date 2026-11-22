"""Full-text search index (SPEC §5.5).

``patterns_fts`` is a contentless FTS5 table (rowid = pattern id) that app code keeps in sync:
call ``index_pattern`` after every change of a pattern's text, tags or sizes, and
``reindex_patterns`` for the patterns affected by a tag or size rename/merge/delete. Trashed
patterns stay indexed (restoring needs no re-index); queries filter on ``deleted_at``.

Querying::

    expr = search.match_expression(q)
    if expr:
        sql += " AND p.id IN (SELECT rowid FROM patterns_fts WHERE patterns_fts MATCH ?)"
"""

import re
import sqlite3
from collections.abc import Iterable

from robeward import db

_TOKEN = re.compile(r"[^\W_]+")  # what the unicode61 tokenizer treats as token characters


def tag_names(conn: sqlite3.Connection, pattern_id: int) -> str:
    """Names of all the pattern's tags (every kind), space-separated."""
    rows = conn.execute(
        """
        SELECT t.name FROM pattern_tags pt JOIN tags t ON t.id = pt.tag_id
        WHERE pt.pattern_id = ? ORDER BY t.kind, t.sort_order, t.name COLLATE LOCALE
        """,
        (pattern_id,),
    )
    return " ".join(r[0] for r in rows)


def size_labels(conn: sqlite3.Connection, pattern_id: int) -> str:
    """The pattern's sizes per system, e.g. "EU 34 36 38 Mezinárodní S M"."""
    rows = conn.execute(
        """
        SELECT s.kind, s.label FROM pattern_sizes ps JOIN sizes s ON s.id = ps.size_id
        WHERE ps.pattern_id = ? ORDER BY s.kind COLLATE LOCALE, s.sort_order, s.id
        """,
        (pattern_id,),
    )
    parts: list[str] = []
    current = None
    for kind, label in rows:
        if kind != current:
            parts.append(kind)
            current = kind
        parts.append(label)
    return " ".join(parts)


def index_pattern(conn: sqlite3.Connection, pattern_id: int) -> None:
    """(Re)write the index row of a pattern; removes it if the pattern doesn't exist."""
    with db.transaction(conn):
        row = conn.execute(
            "SELECT name, fabric_notes, hardware, notes FROM patterns WHERE id = ?", (pattern_id,)
        ).fetchone()
        conn.execute("DELETE FROM patterns_fts WHERE rowid = ?", (pattern_id,))
        if row is None:
            return
        conn.execute(
            """
            INSERT INTO patterns_fts
                (rowid, name, fabric_notes, hardware, notes, tag_names, size_labels)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (pattern_id, row["name"], row["fabric_notes"] or "", row["hardware"] or "",
             row["notes"] or "", tag_names(conn, pattern_id), size_labels(conn, pattern_id)),
        )


def remove_pattern(conn: sqlite3.Connection, pattern_id: int) -> None:
    with db.transaction(conn):
        conn.execute("DELETE FROM patterns_fts WHERE rowid = ?", (pattern_id,))


def reindex_patterns(conn: sqlite3.Connection, pattern_ids: Iterable[int]) -> None:
    """Re-index the given patterns (e.g. those using a renamed tag)."""
    with db.transaction(conn):
        for pattern_id in dict.fromkeys(pattern_ids):
            index_pattern(conn, pattern_id)


def reindex_all(conn: sqlite3.Connection) -> int:
    """Rebuild the whole index; returns the number of patterns indexed."""
    with db.transaction(conn):
        conn.execute("INSERT INTO patterns_fts (patterns_fts) VALUES ('delete-all')")
        ids = [r[0] for r in conn.execute("SELECT id FROM patterns ORDER BY id")]
        for pattern_id in ids:
            index_pattern(conn, pattern_id)
    return len(ids)


def match_expression(user_query: str | None) -> str | None:
    """Turn free text into a safe FTS5 MATCH expression, or ``None`` if there is nothing to find.

    Every word is quoted and prefix-matched (search-as-you-type), and all words must match:
    ``šaty 3`` → ``"šaty"* "3"*``. Operators and punctuation in the input are ignored.
    """
    terms = _TOKEN.findall(user_query or "")
    if not terms:
        return None
    return " ".join(f'"{term}"*' for term in terms)
