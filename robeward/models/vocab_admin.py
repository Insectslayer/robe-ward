"""List management (SPEC §6.7): tags of every kind, sizes and size systems.

Settings → Lists works on these. Usage counts include patterns in the trash, because renames,
merges and deletes affect them too. Changes that alter what a pattern's search row contains
(renames, merges, deletes) re-index exactly the affected patterns and leave their ``updated_at``
alone: the patterns themselves weren't edited.

Errors are ``ValidationError`` with Czech messages under the field names the forms use
(``name``, ``color``, ``target``, ``delete``, ``kind``, ``labels``); unknown ids raise
``NotFound``.
"""

import sqlite3
from collections.abc import Iterable

from robeward import czech, db, search
from robeward.models import NotFound, ValidationError
from robeward.models import sizes as sizes_model
from robeward.models import tags as tags_model

DIRECTIONS = ("up", "down")


# --- colors -------------------------------------------------------------------------------------


def colors(conn: sqlite3.Connection) -> list[dict]:
    """The palette in picker order: ``[{"id", "slug", "name"}, ...]``."""
    rows = conn.execute("SELECT id, slug, name FROM colors ORDER BY sort_order, id")
    return [dict(r) for r in rows]


def _color_id(conn: sqlite3.Connection, slug: str | None) -> int | None:
    """Id of the color ``slug``; ``None``/"" means no color. Unknown slugs are an error."""
    if not slug:
        return None
    row = conn.execute("SELECT id FROM colors WHERE slug = ?", (slug,)).fetchone()
    if row is None:
        raise ValidationError({"color": "Neznámá barva."})
    return int(row[0])


def _reorder(conn: sqlite3.Connection, table: str, ordered_ids: list[int], item_id: int,
             direction: str) -> bool:
    """Swap ``item_id`` with its neighbour in ``ordered_ids`` and renumber ``sort_order`` 1..n.

    Returns False if the item is already first/last. Call inside a transaction.
    """
    if direction not in DIRECTIONS:
        raise ValueError(f"unknown direction {direction!r}")
    index = ordered_ids.index(item_id)
    other = index - 1 if direction == "up" else index + 1
    if not 0 <= other < len(ordered_ids):
        return False
    ordered_ids[index], ordered_ids[other] = ordered_ids[other], ordered_ids[index]
    conn.executemany(f"UPDATE {table} SET sort_order = ? WHERE id = ?",
                     [(order, i) for order, i in enumerate(ordered_ids, start=1)])
    return True


# --- tags ---------------------------------------------------------------------------------------


def _check_kind(kind: str) -> None:
    if kind not in tags_model.TAG_KINDS:
        raise ValueError(f"unknown tag kind {kind!r}")


def list_tags(conn: sqlite3.Connection, kind: str) -> list[dict]:
    """All tags of ``kind`` (hidden ones too) in display order, with ``usage`` (patterns using
    the tag, trash included) and ``builtin``."""
    _check_kind(kind)
    rows = conn.execute(
        """
        SELECT t.id, t.kind, t.slug, t.name, t.is_hidden, t.sort_order, t.color_id,
               c.slug AS color,
               (SELECT count(*) FROM pattern_tags pt WHERE pt.tag_id = t.id) AS usage
        FROM tags t LEFT JOIN colors c ON c.id = t.color_id
        WHERE t.kind = ?
        ORDER BY t.sort_order, t.name COLLATE LOCALE, t.id
        """,
        (kind,),
    )
    return [dict(r, builtin=r["slug"] is not None) for r in rows]


def _tag(conn: sqlite3.Connection, tag_id: int, kind: str | None = None) -> dict:
    tag = tags_model.get_tag(conn, tag_id)
    if tag is None or (kind is not None and tag["kind"] != kind):
        raise NotFound(tag_id)
    return tag


def _tag_patterns(conn: sqlite3.Connection, tag_id: int) -> list[int]:
    return [r[0] for r in conn.execute(
        "SELECT pattern_id FROM pattern_tags WHERE tag_id = ? ORDER BY pattern_id", (tag_id,))]


def tag_usage(conn: sqlite3.Connection, tag_id: int) -> int:
    """Number of patterns (trash included) that use the tag."""
    return conn.execute("SELECT count(*) FROM pattern_tags WHERE tag_id = ?",
                        (tag_id,)).fetchone()[0]


def _unique_tag_name(conn: sqlite3.Connection, kind: str, name: str,
                     exclude_id: int | None = None) -> str:
    cleaned = tags_model.clean_name(name)
    if tags_model.name_taken(conn, kind, cleaned, exclude_id):
        raise ValidationError({"name": f"Položka „{cleaned}“ už v tomto seznamu je."})
    return cleaned


def create_tag(conn: sqlite3.Connection, kind: str, name: str,
               color: str | None = None) -> int:
    """Create a user tag at the end of the display order; returns its id."""
    _check_kind(kind)
    cleaned = _unique_tag_name(conn, kind, name)
    color_id = _color_id(conn, color)
    with db.transaction(conn):
        order = conn.execute("SELECT coalesce(max(sort_order), 0) + 1 FROM tags WHERE kind = ?",
                             (kind,)).fetchone()[0]
        cur = conn.execute(
            "INSERT INTO tags (kind, name, sort_order, color_id) VALUES (?, ?, ?, ?)",
            (kind, cleaned, order, color_id))
        return int(cur.lastrowid)


def rename_tag(conn: sqlite3.Connection, tag_id: int, name: str) -> None:
    """Rename a tag (built-ins too) and re-index the patterns that use it."""
    tag = _tag(conn, tag_id)
    cleaned = _unique_tag_name(conn, tag["kind"], name, exclude_id=tag_id)
    if cleaned == tag["name"]:
        return
    with db.transaction(conn):
        conn.execute("UPDATE tags SET name = ? WHERE id = ?", (cleaned, tag_id))
        search.reindex_patterns(conn, _tag_patterns(conn, tag_id))


def set_tag_color(conn: sqlite3.Connection, tag_id: int, color: str | None) -> None:
    _tag(conn, tag_id)
    color_id = _color_id(conn, color)
    with db.transaction(conn):
        conn.execute("UPDATE tags SET color_id = ? WHERE id = ?", (color_id, tag_id))


def set_tag_hidden(conn: sqlite3.Connection, tag_id: int, hidden: bool) -> None:
    _tag(conn, tag_id)
    with db.transaction(conn):
        conn.execute("UPDATE tags SET is_hidden = ? WHERE id = ?", (int(hidden), tag_id))


def move_tag(conn: sqlite3.Connection, tag_id: int, direction: str) -> bool:
    """Move a tag one place up or down in its list; False if it is already at that end."""
    tag = _tag(conn, tag_id)
    with db.transaction(conn):
        ordered = [t["id"] for t in list_tags(conn, tag["kind"])]
        return _reorder(conn, "tags", ordered, tag_id, direction)


def delete_tag(conn: sqlite3.Connection, tag_id: int) -> list[int]:
    """Delete a user tag; it disappears from every pattern (cascade). Returns the affected
    pattern ids. Built-in tags can't be deleted (``ValidationError``, field ``delete``)."""
    tag = _tag(conn, tag_id)
    if tag["slug"] is not None:
        raise ValidationError({"delete": "Vestavěnou položku nelze smazat, můžete ji skrýt."})
    with db.transaction(conn):
        affected = _tag_patterns(conn, tag_id)
        conn.execute("DELETE FROM tags WHERE id = ?", (tag_id,))
        search.reindex_patterns(conn, affected)
    return affected


def merge_tag(conn: sqlite3.Connection, source_id: int, target_id: int) -> list[int]:
    """Move every use of ``source_id`` to ``target_id`` (same kind), then delete the source, or
    hide it if it is built-in. Returns the affected pattern ids."""
    source = _tag(conn, source_id)
    try:
        target = _tag(conn, target_id, source["kind"])
    except NotFound:
        raise ValidationError({"target": "Vyberte položku ze stejného seznamu."}) from None
    if target["id"] == source["id"]:
        raise ValidationError({"target": "Položku nelze sloučit samu se sebou."})
    with db.transaction(conn):
        affected = _tag_patterns(conn, source_id)
        conn.executemany("INSERT OR IGNORE INTO pattern_tags (pattern_id, tag_id) VALUES (?, ?)",
                         [(pid, target_id) for pid in affected])
        conn.execute("DELETE FROM pattern_tags WHERE tag_id = ?", (source_id,))
        if source["slug"] is None:
            conn.execute("DELETE FROM tags WHERE id = ?", (source_id,))
        else:
            conn.execute("UPDATE tags SET is_hidden = 1 WHERE id = ?", (source_id,))
        search.reindex_patterns(conn, affected)
    return affected


# --- sizes --------------------------------------------------------------------------------------


def list_systems(conn: sqlite3.Connection) -> list[dict]:
    """Every size system with all its sizes (hidden too) and usage counts (trash included).

    ``[{"kind", "color" (shared slug or None), "mixed" (sizes differ in color), "usage"
    (patterns using any size of the system), "sizes": [size + usage]}]``.
    """
    groups = sizes_model.systems(conn, include_hidden=True)
    usage = dict(conn.execute("SELECT size_id, count(*) FROM pattern_sizes GROUP BY size_id"))
    system_usage = dict(conn.execute(
        """
        SELECT s.kind, count(DISTINCT ps.pattern_id)
        FROM pattern_sizes ps JOIN sizes s ON s.id = ps.size_id GROUP BY s.kind
        """))
    for group in groups:
        for size in group["sizes"]:
            size["usage"] = usage.get(size["id"], 0)
        palette = {s["color"] for s in group["sizes"]}
        group["mixed"] = len(palette) > 1
        group["color"] = next(iter(palette)) if len(palette) == 1 else None
        group["usage"] = system_usage.get(group["kind"], 0)
    return groups


def _size(conn: sqlite3.Connection, size_id: int) -> dict:
    found = sizes_model.get_sizes(conn, [size_id])
    if not found:
        raise NotFound(size_id)
    return found[0]


def _system_kind(conn: sqlite3.Connection, kind: str) -> str | None:
    """The stored spelling of the system matching ``kind`` (case/diacritic-insensitive)."""
    row = conn.execute("SELECT kind FROM sizes WHERE fold(kind) = ? LIMIT 1",
                       (czech.fold(kind or ""),)).fetchone()
    return row[0] if row else None


def _require_system(conn: sqlite3.Connection, kind: str) -> str:
    row = conn.execute("SELECT 1 FROM sizes WHERE kind = ? LIMIT 1", (kind,)).fetchone()
    if row is None:
        raise NotFound(kind)
    return kind


def _system_patterns(conn: sqlite3.Connection, kind: str) -> list[int]:
    return [r[0] for r in conn.execute(
        """
        SELECT DISTINCT ps.pattern_id FROM pattern_sizes ps JOIN sizes s ON s.id = ps.size_id
        WHERE s.kind = ? ORDER BY ps.pattern_id
        """, (kind,))]


def _size_patterns(conn: sqlite3.Connection, size_id: int) -> list[int]:
    return [r[0] for r in conn.execute(
        "SELECT pattern_id FROM pattern_sizes WHERE size_id = ? ORDER BY pattern_id", (size_id,))]


def size_usage(conn: sqlite3.Connection, size_id: int) -> int:
    return conn.execute("SELECT count(*) FROM pattern_sizes WHERE size_id = ?",
                        (size_id,)).fetchone()[0]


def _clean_label(label: str) -> str:
    cleaned = " ".join((label or "").split())
    if not cleaned:
        raise ValidationError({"labels": "Zadejte alespoň jednu velikost."})
    if len(cleaned) > sizes_model.MAX_LABEL_LENGTH:
        raise ValidationError(
            {"labels": f"Velikost může mít nejvýše {sizes_model.MAX_LABEL_LENGTH} znaků."})
    return cleaned


def _clean_kind(kind: str) -> str:
    cleaned = " ".join((kind or "").split())
    if not cleaned:
        raise ValidationError({"kind": "Vyplňte název soustavy velikostí."})
    if len(cleaned) > sizes_model.MAX_KIND_LENGTH:
        raise ValidationError(
            {"kind": f"Název může mít nejvýše {sizes_model.MAX_KIND_LENGTH} znaků."})
    return cleaned


def add_sizes(conn: sqlite3.Connection, kind: str, labels: str | Iterable[str]) -> list[int]:
    """Add sizes (a comma-separated string or a list of labels) to the end of a system.

    An unknown ``kind`` creates a new system; an existing one is matched case- and
    diacritic-insensitively. Labels the system already has are skipped; new sizes take the
    color the system uses (that of its last size). Returns the new size ids.
    """
    kind = _clean_kind(kind)
    parsed = sizes_model.parse_labels(labels) if isinstance(labels, str) else \
        list(dict.fromkeys(" ".join(label.split()) for label in labels if label.strip()))
    if not parsed:
        raise ValidationError({"labels": "Zadejte alespoň jednu velikost."})
    for label in parsed:
        _clean_label(label)
    existing_kind = _system_kind(conn, kind)
    if existing_kind is None:
        return sizes_model.create_system(conn, kind, parsed)
    with db.transaction(conn):
        rows = conn.execute(
            "SELECT label, sort_order, color_id FROM sizes WHERE kind = ? ORDER BY sort_order, id",
            (existing_kind,)).fetchall()
        known = {czech.fold(r["label"]) for r in rows}
        new = []
        for label in parsed:
            if czech.fold(label) not in known:
                known.add(czech.fold(label))
                new.append(label)
        if not new:
            raise ValidationError({"labels": "Všechny zadané velikosti už v soustavě jsou."})
        order = max((r["sort_order"] for r in rows), default=0)
        color_id = rows[-1]["color_id"] if rows else None
        return [
            int(conn.execute(
                "INSERT INTO sizes (kind, label, sort_order, color_id) VALUES (?, ?, ?, ?)",
                (existing_kind, label, order + offset, color_id)).lastrowid)
            for offset, label in enumerate(new, start=1)
        ]


def rename_system(conn: sqlite3.Connection, kind: str, new_kind: str) -> None:
    """Rename a size system (updates ``kind`` of all its sizes); re-indexes its patterns."""
    _require_system(conn, kind)
    cleaned = _clean_kind(new_kind)
    if cleaned == kind:
        return
    other = _system_kind(conn, cleaned)
    if other is not None and other != kind:
        raise ValidationError({"kind": f"Soustava „{cleaned}“ už existuje."})
    with db.transaction(conn):
        conn.execute("UPDATE sizes SET kind = ? WHERE kind = ?", (cleaned, kind))
        search.reindex_patterns(conn, _system_patterns(conn, cleaned))


def set_system_color(conn: sqlite3.Connection, kind: str, color: str | None) -> None:
    """Set the color of every size of the system."""
    _require_system(conn, kind)
    color_id = _color_id(conn, color)
    with db.transaction(conn):
        conn.execute("UPDATE sizes SET color_id = ? WHERE kind = ?", (color_id, kind))


def rename_size(conn: sqlite3.Connection, size_id: int, label: str) -> None:
    """Rename a size (unique within its system, case/diacritic-insensitive); re-indexes."""
    size = _size(conn, size_id)
    cleaned = _clean_label(label)
    if cleaned == size["label"]:
        return
    clash = conn.execute("SELECT 1 FROM sizes WHERE kind = ? AND fold(label) = ? AND id != ?",
                         (size["kind"], czech.fold(cleaned), size_id)).fetchone()
    if clash:
        raise ValidationError({"labels": f"Velikost „{cleaned}“ už v soustavě je."})
    with db.transaction(conn):
        conn.execute("UPDATE sizes SET label = ? WHERE id = ?", (cleaned, size_id))
        search.reindex_patterns(conn, _size_patterns(conn, size_id))


def set_size_color(conn: sqlite3.Connection, size_id: int, color: str | None) -> None:
    _size(conn, size_id)
    color_id = _color_id(conn, color)
    with db.transaction(conn):
        conn.execute("UPDATE sizes SET color_id = ? WHERE id = ?", (color_id, size_id))


def set_size_hidden(conn: sqlite3.Connection, size_id: int, hidden: bool) -> None:
    _size(conn, size_id)
    with db.transaction(conn):
        conn.execute("UPDATE sizes SET is_hidden = ? WHERE id = ?", (int(hidden), size_id))


def move_size(conn: sqlite3.Connection, size_id: int, direction: str) -> bool:
    """Move a size one place up or down within its system; False if already at that end."""
    size = _size(conn, size_id)
    with db.transaction(conn):
        ordered = [r[0] for r in conn.execute(
            "SELECT id FROM sizes WHERE kind = ? ORDER BY sort_order, id", (size["kind"],))]
        return _reorder(conn, "sizes", ordered, size_id, direction)


def delete_size(conn: sqlite3.Connection, size_id: int) -> list[int]:
    """Delete a size; it is removed from every pattern (cascade). The system disappears with
    its last size. Returns the affected pattern ids (re-indexed)."""
    _size(conn, size_id)
    with db.transaction(conn):
        affected = _size_patterns(conn, size_id)
        conn.execute("DELETE FROM sizes WHERE id = ?", (size_id,))
        search.reindex_patterns(conn, affected)
    return affected
