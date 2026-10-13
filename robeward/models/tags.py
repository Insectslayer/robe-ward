"""Tags of the three kinds (garment_type, audience, general) and pattern_tags."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable

from robeward import vocab
from robeward.db import sort_key
from robeward.models.common import ValidationError, clean_text, match_key, placeholders

KINDS = ("garment_type", "audience", "general")
MAX_TAG_LEN = 60


def _check_kind(kind: str) -> None:
    if kind not in KINDS:
        raise ValueError(f"unknown tag kind {kind!r}")


def tag_dict(row) -> dict:
    return {"id": row["id"], "kind": row["kind"], "slug": row["slug"], "name": row["name"],
            "is_hidden": bool(row["is_hidden"]), "sort_order": row["sort_order"],
            "display_name": vocab.display_name(row["kind"], row["slug"], row["name"])}


def _sorted(tags: list[dict]) -> list[dict]:
    return sorted(tags, key=lambda t: (t["sort_order"], sort_key(t["display_name"])))


def list_tags(conn: sqlite3.Connection, kind: str, include_hidden: bool = False) -> list[dict]:
    """Tags of a kind in display order (sort_order, then name in the active locale)."""
    _check_kind(kind)
    sql = "SELECT * FROM tags WHERE kind = ?" + ("" if include_hidden else " AND is_hidden = 0")
    return _sorted([tag_dict(r) for r in conn.execute(sql, (kind,))])


def get_tag(conn: sqlite3.Connection, tag_id: int) -> dict | None:
    row = conn.execute("SELECT * FROM tags WHERE id = ?", (tag_id,)).fetchone()
    return tag_dict(row) if row else None


def _names_for_matching(row) -> set[str]:
    keys = {match_key(row["name"])} if row["name"] else set()
    if row["slug"]:
        keys.add(match_key(row["slug"]))
        keys.add(match_key(row["slug"].replace("_", " ")))
        if not row["name"]:
            keys |= {match_key(n) for n in vocab.all_locale_names(row["kind"], row["slug"])}
    keys.discard("")
    return keys


def find_tag(conn: sqlite3.Connection, kind: str, name: str) -> dict | None:
    """A tag of `kind` whose name matches case- and diacritic-insensitively. Built-ins
    match by slug and by their display name in any available locale."""
    _check_kind(kind)
    key = match_key(name)
    if not key:
        return None
    rows = conn.execute("SELECT * FROM tags WHERE kind = ? ORDER BY is_hidden, id",
                        (kind,)).fetchall()
    # Prefer an exact match on the literal/current name over translations and slugs.
    for row in rows:
        if row["name"] and match_key(row["name"]) == key:
            return tag_dict(row)
    for row in rows:
        if key in _names_for_matching(row):
            return tag_dict(row)
    return None


def get_or_create_tag(conn: sqlite3.Connection, kind: str, name: str) -> int:
    """Id of the matching tag, creating a user tag if there is none. Call inside a
    transaction."""
    clean = clean_text(name)
    if not clean:
        raise ValidationError("empty tag name")
    clean = " ".join(clean.split())
    if len(clean) > MAX_TAG_LEN:
        raise ValidationError("tag name too long")
    found = find_tag(conn, kind, clean)
    if found:
        return found["id"]
    next_order = conn.execute("SELECT coalesce(max(sort_order), -1) + 1 FROM tags WHERE kind = ?",
                              (kind,)).fetchone()[0]
    cur = conn.execute("INSERT INTO tags (kind, name, sort_order) VALUES (?, ?, ?)",
                       (kind, clean, next_order))
    return cur.lastrowid


def resolve_tag_refs(conn: sqlite3.Connection, kind: str,
                     refs: Iterable[int | str]) -> list[int]:
    """Turn a list of tag ids (int) and names (str; get-or-create) into unique ids of
    `kind`, keeping order. Unknown ids or ids of another kind are ignored."""
    out: list[int] = []
    for ref in refs:
        if isinstance(ref, int):
            row = conn.execute("SELECT id FROM tags WHERE id = ? AND kind = ?",
                               (ref, kind)).fetchone()
            tag_id = row[0] if row else None
        else:
            tag_id = get_or_create_tag(conn, kind, ref)
        if tag_id is not None and tag_id not in out:
            out.append(tag_id)
    return out


def set_pattern_tags(conn: sqlite3.Connection, pattern_id: int, kind: str,
                     tag_ids: Iterable[int]) -> None:
    """Replace the pattern's tags of one kind."""
    _check_kind(kind)
    conn.execute("DELETE FROM pattern_tags WHERE pattern_id = ? AND tag_id IN "
                 "(SELECT id FROM tags WHERE kind = ?)", (pattern_id, kind))
    conn.executemany("INSERT OR IGNORE INTO pattern_tags (pattern_id, tag_id) VALUES (?, ?)",
                     [(pattern_id, t) for t in tag_ids])


def tags_for_patterns(conn: sqlite3.Connection,
                      pattern_ids: Iterable[int]) -> dict[int, dict[str, list[dict]]]:
    """{pattern_id: {kind: [tag, …]}} for many patterns at once (library cards)."""
    ids = list(pattern_ids)
    out: dict[int, dict[str, list[dict]]] = {pid: {k: [] for k in KINDS} for pid in ids}
    if not ids:
        return out
    rows = conn.execute(
        f"SELECT pt.pattern_id, t.* FROM pattern_tags pt JOIN tags t ON t.id = pt.tag_id "
        f"WHERE pt.pattern_id IN ({placeholders(ids)})", ids).fetchall()
    for row in rows:
        out[row["pattern_id"]][row["kind"]].append(tag_dict(row))
    for kinds in out.values():
        for kind in KINDS:
            kinds[kind] = _sorted(kinds[kind])
    return out


def pattern_tags(conn: sqlite3.Connection, pattern_id: int) -> dict[str, list[dict]]:
    return tags_for_patterns(conn, [pattern_id])[pattern_id]


def suggest_tags(conn: sqlite3.Connection, kind: str, query: str = "",
                 limit: int = 20) -> list[dict]:
    """Visible tags whose display name (or, for built-ins, any translation) contains the
    query; prefix matches first."""
    key = match_key(query)
    results = []
    for tag in list_tags(conn, kind):
        names = {match_key(tag["display_name"])}
        if tag["slug"] and not tag["name"]:
            names |= {match_key(n) for n in vocab.all_locale_names(kind, tag["slug"])}
        if not key or any(n.startswith(key) for n in names):
            rank = 0
        elif any(key in n for n in names):
            rank = 1
        else:
            continue
        results.append((rank, tag))
    results.sort(key=lambda rt: rt[0])
    return [t for _, t in results[:limit]]
