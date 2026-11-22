"""Tags: garment types, audiences, fabrics and general tags (SPEC §5.2).

Rows are returned as dicts with the tag columns plus ``color`` (the color slug or ``None``).
"""

import sqlite3
from collections.abc import Iterable
from typing import Any

from robeward import czech, db
from robeward.models import ValidationError

TAG_KINDS = ("garment_type", "audience", "fabric", "general")
MAX_NAME_LENGTH = 100

_SELECT = """
    SELECT t.id, t.kind, t.slug, t.name, t.is_hidden, t.sort_order, t.color_id,
           c.slug AS color
    FROM tags t LEFT JOIN colors c ON c.id = t.color_id
"""
_ORDER = "ORDER BY t.sort_order, t.name COLLATE LOCALE, t.id"


def _check_kind(kind: str) -> None:
    if kind not in TAG_KINDS:
        raise ValueError(f"unknown tag kind {kind!r}")


def list_tags(conn: sqlite3.Connection, kind: str, include_hidden: bool = False) -> list[dict]:
    """Tags of one kind in display order."""
    _check_kind(kind)
    hidden = "" if include_hidden else "AND t.is_hidden = 0"
    rows = conn.execute(f"{_SELECT} WHERE t.kind = ? {hidden} {_ORDER}", (kind,))
    return [dict(r) for r in rows]


def get_tag(conn: sqlite3.Connection, tag_id: int) -> dict | None:
    row = conn.execute(f"{_SELECT} WHERE t.id = ?", (tag_id,)).fetchone()
    return dict(row) if row else None


def get_tags(conn: sqlite3.Connection, tag_ids: Iterable[int]) -> list[dict]:
    """Existing tags among ``tag_ids`` (unknown ids are left out), in display order."""
    ids = list(dict.fromkeys(int(i) for i in tag_ids))
    if not ids:
        return []
    marks = ",".join("?" * len(ids))
    rows = conn.execute(f"{_SELECT} WHERE t.id IN ({marks}) ORDER BY t.kind, "
                        f"t.sort_order, t.name COLLATE LOCALE, t.id", ids)
    return [dict(r) for r in rows]


def find_by_name(conn: sqlite3.Connection, kind: str, name: str) -> dict | None:
    """The tag of ``kind`` whose name equals ``name`` ignoring case and diacritics."""
    _check_kind(kind)
    row = conn.execute(f"{_SELECT} WHERE t.kind = ? AND fold(t.name) = ? {_ORDER} LIMIT 1",
                       (kind, czech.fold(name))).fetchone()
    return dict(row) if row else None


def name_taken(conn: sqlite3.Connection, kind: str, name: str,
               exclude_id: int | None = None) -> bool:
    """True if another tag of ``kind`` has this name (case- and diacritic-insensitive)."""
    _check_kind(kind)
    row = conn.execute(
        "SELECT 1 FROM tags WHERE kind = ? AND fold(name) = ? AND id IS NOT ?",
        (kind, czech.fold(name), exclude_id),
    ).fetchone()
    return row is not None


def clean_name(name: str) -> str:
    """Normalise whitespace; raises ``ValidationError`` for an empty or too long name."""
    cleaned = " ".join((name or "").split())
    if not cleaned:
        raise ValidationError({"name": "Vyplňte název."})
    if len(cleaned) > MAX_NAME_LENGTH:
        raise ValidationError({"name": f"Název může mít nejvýše {MAX_NAME_LENGTH} znaků."})
    return cleaned


def find_or_create(conn: sqlite3.Connection, kind: str, name: str) -> int:
    """Id of the tag named ``name`` (matched via fold, or by built-in slug), else a new user tag
    at the end of the display order."""
    _check_kind(kind)
    cleaned = clean_name(name)
    existing = find_by_name(conn, kind, cleaned)
    if existing:
        return existing["id"]
    row = conn.execute("SELECT id FROM tags WHERE kind = ? AND slug = ?",
                       (kind, cleaned.casefold())).fetchone()
    if row:
        return row["id"]
    with db.transaction(conn):
        order = conn.execute("SELECT coalesce(max(sort_order), 0) + 1 FROM tags WHERE kind = ?",
                             (kind,)).fetchone()[0]
        cur = conn.execute("INSERT INTO tags (kind, name, sort_order) VALUES (?, ?, ?)",
                           (kind, cleaned, order))
        return int(cur.lastrowid)


def _group(rows: Iterable[Any]) -> dict[str, list[dict]]:
    grouped: dict[str, list[dict]] = {kind: [] for kind in TAG_KINDS}
    for row in rows:
        grouped[row["kind"]].append(dict(row))
    return grouped


def tags_by_kind_for_pattern(conn: sqlite3.Connection, pattern_id: int) -> dict[str, list[dict]]:
    """The pattern's tags as ``{kind: [tag, ...]}`` for every kind (hidden tags included)."""
    rows = conn.execute(
        f"{_SELECT} JOIN pattern_tags pt ON pt.tag_id = t.id WHERE pt.pattern_id = ? {_ORDER}",
        (pattern_id,),
    )
    return _group(rows)


def tags_by_kind_for_patterns(conn: sqlite3.Connection,
                              pattern_ids: Iterable[int]) -> dict[int, dict[str, list[dict]]]:
    """``tags_by_kind_for_pattern`` for many patterns at once (e.g. library cards)."""
    ids = list(dict.fromkeys(int(i) for i in pattern_ids))
    result: dict[int, dict[str, list[dict]]] = {pid: _group([]) for pid in ids}
    if not ids:
        return result
    marks = ",".join("?" * len(ids))
    rows = conn.execute(
        f"""
        SELECT pt.pattern_id, t.id, t.kind, t.slug, t.name, t.is_hidden, t.sort_order,
               t.color_id, c.slug AS color
        FROM pattern_tags pt JOIN tags t ON t.id = pt.tag_id
        LEFT JOIN colors c ON c.id = t.color_id
        WHERE pt.pattern_id IN ({marks}) {_ORDER}
        """,
        ids,
    )
    for row in rows:
        tag = dict(row)
        result[tag.pop("pattern_id")][tag["kind"]].append(tag)
    return result
