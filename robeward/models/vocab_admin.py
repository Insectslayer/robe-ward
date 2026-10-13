"""Vocabulary management (Settings → Lists, SPEC §6.7).

Five vocabularies share one interface: the three tag kinds (garment_type, audience,
general; table `tags`), size systems (`size_systems`, with their `sizes`) and
measurement types (`measurement_types`).

Rules:
- Names are unique per vocabulary, compared with `match_key` (case/diacritic
  insensitive) against every other entry's display name, and against the names a
  non-renamed built-in has in any locale.
- Built-ins (slug set) can be renamed (sets `name`), reset to their default name
  (`name` = NULL) and hidden, but never deleted. Merging a built-in into another entry
  moves its references and hides it instead of deleting it.
- User entries (slug NULL) can be deleted; references go with them (FK cascades).
- Tag changes that affect display names re-index the affected patterns' FTS rows.
- Pattern `updated_at` is not bumped by vocabulary changes.

Every mutating function runs its own transaction; ValidationError carries a message
ready for display (translated at call time, i.e. during the request).
"""

from __future__ import annotations

import sqlite3

from robeward import search, vocab
from robeward.db import sort_key, transaction
from robeward.i18n import _, pgettext
from robeward.models.common import NotFound, ValidationError, match_key
from robeward.sizes import MAX_SIZE_LABEL_LEN, MAX_SIZES_PER_SYSTEM

TAG_KINDS = ("garment_type", "audience", "general")
VOCABS = (*TAG_KINDS, "size_system", "measurement_type")
MAX_NAME_LEN = 60

_TABLES = {"size_system": "size_systems", "measurement_type": "measurement_types"}


def _check_vocab(vocab_name: str) -> None:
    if vocab_name not in VOCABS:
        raise ValueError(f"unknown vocabulary {vocab_name!r}")


def _table(vocab_name: str) -> str:
    return "tags" if vocab_name in TAG_KINDS else _TABLES[vocab_name]


def _rows(conn: sqlite3.Connection, vocab_name: str) -> list[sqlite3.Row]:
    if vocab_name in TAG_KINDS:
        return conn.execute("SELECT * FROM tags WHERE kind = ?", (vocab_name,)).fetchall()
    return conn.execute(f"SELECT * FROM {_table(vocab_name)}").fetchall()


def default_name(vocab_name: str, slug: str | None) -> str | None:
    """Translated built-in name (ignoring any rename), or None for user entries."""
    if not slug:
        return None
    msgid = vocab.builtin_msgid(vocab_name, slug) if vocab_name != "general" else None
    if msgid is None:
        return slug
    return pgettext(vocab.CONTEXTS[vocab_name], msgid)


def _entry(vocab_name: str, row) -> dict:
    return {"id": row["id"], "slug": row["slug"], "name": row["name"],
            "display_name": vocab.display_name(vocab_name, row["slug"], row["name"]),
            "default_name": default_name(vocab_name, row["slug"]),
            "is_builtin": row["slug"] is not None, "is_hidden": bool(row["is_hidden"]),
            "sort_order": row["sort_order"]}


def _ordered(entries: list[dict]) -> list[dict]:
    return sorted(entries, key=lambda e: (e["sort_order"], sort_key(e["display_name"]), e["id"]))


# --- usage -----------------------------------------------------------------------------------

def usage_counts(conn: sqlite3.Connection, vocab_name: str) -> dict[int, int]:
    """{entry id: number of patterns (active or in the trash) using it}."""
    _check_vocab(vocab_name)
    if vocab_name in TAG_KINDS:
        sql = ("SELECT pt.tag_id, count(*) FROM pattern_tags pt JOIN tags t ON t.id = pt.tag_id "
               "WHERE t.kind = ? GROUP BY pt.tag_id")
        return dict(conn.execute(sql, (vocab_name,)).fetchall())
    if vocab_name == "size_system":
        sql = ("SELECT s.system_id, count(DISTINCT ps.pattern_id) FROM pattern_sizes ps "
               "JOIN sizes s ON s.id = ps.size_id GROUP BY s.system_id")
    else:
        sql = ("SELECT measurement_type_id, count(DISTINCT pattern_id) "
               "FROM pattern_measurements GROUP BY measurement_type_id")
    return dict(conn.execute(sql).fetchall())


def size_usage_counts(conn: sqlite3.Connection, system_id: int) -> dict[int, int]:
    """{size id: number of patterns including it} for one system."""
    return dict(conn.execute(
        "SELECT ps.size_id, count(*) FROM pattern_sizes ps JOIN sizes s ON s.id = ps.size_id "
        "WHERE s.system_id = ? GROUP BY ps.size_id", (system_id,)).fetchall())


def _patterns_using(conn: sqlite3.Connection, vocab_name: str, entry_id: int) -> list[int]:
    if vocab_name in TAG_KINDS:
        sql = "SELECT pattern_id FROM pattern_tags WHERE tag_id = ?"
    elif vocab_name == "size_system":
        sql = ("SELECT DISTINCT ps.pattern_id FROM pattern_sizes ps "
               "JOIN sizes s ON s.id = ps.size_id WHERE s.system_id = ?")
    else:
        sql = "SELECT DISTINCT pattern_id FROM pattern_measurements WHERE measurement_type_id = ?"
    return [r[0] for r in conn.execute(sql, (entry_id,))]


def _reindex(conn: sqlite3.Connection, pattern_ids) -> None:
    for pid in sorted(set(pattern_ids)):
        search.index_pattern(conn, pid)


# --- reading ---------------------------------------------------------------------------------

def list_entries(conn: sqlite3.Connection, vocab_name: str) -> list[dict]:
    """All entries (hidden included) in display order, each with `usage`; size systems
    also carry `sizes` ([{id, label, ordinal, usage}])."""
    _check_vocab(vocab_name)
    usage = usage_counts(conn, vocab_name)
    entries = _ordered([_entry(vocab_name, r) for r in _rows(conn, vocab_name)])
    for e in entries:
        e["usage"] = usage.get(e["id"], 0)
    if vocab_name == "size_system":
        by_id = {e["id"]: e for e in entries}
        for e in entries:
            e["sizes"] = []
        for r in conn.execute("SELECT s.id, s.system_id, s.label, s.ordinal, "
                              "(SELECT count(*) FROM pattern_sizes ps WHERE ps.size_id = s.id) "
                              "AS usage FROM sizes s ORDER BY s.system_id, s.ordinal, s.id"):
            if r["system_id"] in by_id:
                by_id[r["system_id"]]["sizes"].append(
                    {"id": r["id"], "label": r["label"], "ordinal": r["ordinal"],
                     "usage": r["usage"]})
    return entries


def get_entry(conn: sqlite3.Connection, vocab_name: str, entry_id: int) -> dict:
    """One entry (with usage, and sizes for size systems); NotFound if missing or of
    another tag kind."""
    for e in list_entries(conn, vocab_name):
        if e["id"] == entry_id:
            return e
    raise NotFound(entry_id)


# --- name validation ----------------------------------------------------------------------

def _match_keys(vocab_name: str, row) -> set[str]:
    """Names an entry is known by: its display name, plus every locale's name for a
    non-renamed built-in."""
    keys = {match_key(vocab.display_name(vocab_name, row["slug"], row["name"]))}
    if row["slug"] and not row["name"] and vocab_name != "general":
        keys |= {match_key(n) for n in vocab.all_locale_names(vocab_name, row["slug"])}
    keys.discard("")
    return keys


def clean_name(name: str | None) -> str:
    """Whitespace-collapsed name; ValidationError if empty or too long."""
    clean = " ".join((name or "").split())
    if not clean:
        raise ValidationError(_("Enter a name."), field="name")
    if len(clean) > MAX_NAME_LEN:
        raise ValidationError(_("The name is too long."), field="name")
    return clean


def check_name_free(conn: sqlite3.Connection, vocab_name: str, name: str,
                    exclude_id: int | None = None) -> None:
    """ValidationError if another entry of the vocabulary is already known by `name`."""
    key = match_key(name)
    for row in _rows(conn, vocab_name):
        if row["id"] != exclude_id and key in _match_keys(vocab_name, row):
            raise ValidationError(
                _("“%(name)s” is already in this list.")
                % {"name": vocab.display_name(vocab_name, row["slug"], row["name"])},
                field="name")


def _row(conn: sqlite3.Connection, vocab_name: str, entry_id: int) -> sqlite3.Row:
    _check_vocab(vocab_name)
    if vocab_name in TAG_KINDS:
        row = conn.execute("SELECT * FROM tags WHERE id = ? AND kind = ?",
                           (entry_id, vocab_name)).fetchone()
    else:
        row = conn.execute(f"SELECT * FROM {_table(vocab_name)} WHERE id = ?",
                           (entry_id,)).fetchone()
    if row is None:
        raise NotFound(entry_id)
    return row


def _next_order(conn: sqlite3.Connection, vocab_name: str) -> int:
    if vocab_name in TAG_KINDS:
        return conn.execute("SELECT coalesce(max(sort_order), -1) + 1 FROM tags WHERE kind = ?",
                            (vocab_name,)).fetchone()[0]
    return conn.execute(f"SELECT coalesce(max(sort_order), -1) + 1 FROM {_table(vocab_name)}"
                        ).fetchone()[0]


# --- create / rename / reset / hide ---------------------------------------------------------

def create_entry(conn: sqlite3.Connection, vocab_name: str, name: str,
                 size_labels: list[str] | None = None) -> int:
    """Add a user entry at the end of the list. Size systems need `size_labels`."""
    _check_vocab(vocab_name)
    with transaction(conn):
        clean = clean_name(name)
        check_name_free(conn, vocab_name, clean)
        order = _next_order(conn, vocab_name)
        if vocab_name in TAG_KINDS:
            return conn.execute("INSERT INTO tags (kind, name, sort_order) VALUES (?, ?, ?)",
                                (vocab_name, clean, order)).lastrowid
        if vocab_name == "measurement_type":
            return conn.execute(
                "INSERT INTO measurement_types (name, sort_order, is_filterable) VALUES (?, ?, 1)",
                (clean, order)).lastrowid
        labels = _check_new_labels([], size_labels or [])
        if not labels:
            raise ValidationError(_("Enter at least one size."), field="sizes")
        system_id = conn.execute("INSERT INTO size_systems (name, sort_order) VALUES (?, ?)",
                                 (clean, order)).lastrowid
        conn.executemany("INSERT INTO sizes (system_id, label, ordinal) VALUES (?, ?, ?)",
                         [(system_id, label, i) for i, label in enumerate(labels)])
        return system_id


def rename_entry(conn: sqlite3.Connection, vocab_name: str, entry_id: int, name: str) -> None:
    """Rename an entry. For a built-in, entering its default name resets the rename."""
    with transaction(conn):
        row = _row(conn, vocab_name, entry_id)
        clean = clean_name(name)
        check_name_free(conn, vocab_name, clean, exclude_id=entry_id)
        new = clean
        if row["slug"] and clean == default_name(vocab_name, row["slug"]):
            new = None
        if new == row["name"]:
            return
        conn.execute(f"UPDATE {_table(vocab_name)} SET name = ? WHERE id = ?", (new, entry_id))
        if vocab_name in TAG_KINDS:
            _reindex(conn, _patterns_using(conn, vocab_name, entry_id))


def reset_name(conn: sqlite3.Connection, vocab_name: str, entry_id: int) -> None:
    """Give a renamed built-in back its translated default name."""
    with transaction(conn):
        row = _row(conn, vocab_name, entry_id)
        if not row["slug"]:
            raise ValidationError(_("Only built-in entries have a default name."))
        if row["name"] is None:
            return
        check_name_free(conn, vocab_name, default_name(vocab_name, row["slug"]),
                        exclude_id=entry_id)
        conn.execute(f"UPDATE {_table(vocab_name)} SET name = NULL WHERE id = ?", (entry_id,))
        if vocab_name in TAG_KINDS:
            _reindex(conn, _patterns_using(conn, vocab_name, entry_id))


def set_hidden(conn: sqlite3.Connection, vocab_name: str, entry_id: int, hidden: bool) -> None:
    """Hidden entries stay on the patterns that use them but aren't offered in pickers,
    filters or autocomplete."""
    with transaction(conn):
        _row(conn, vocab_name, entry_id)
        conn.execute(f"UPDATE {_table(vocab_name)} SET is_hidden = ? WHERE id = ?",
                     (int(hidden), entry_id))


def move_entry(conn: sqlite3.Connection, vocab_name: str, entry_id: int, offset: int) -> None:
    """Move an entry up (-1) or down (+1) in display order; renumbers sort_order."""
    with transaction(conn):
        _row(conn, vocab_name, entry_id)
        ids = [e["id"] for e in _ordered([_entry(vocab_name, r)
                                          for r in _rows(conn, vocab_name)])]
        i = ids.index(entry_id)
        j = i + (1 if offset > 0 else -1)
        if 0 <= j < len(ids):
            ids[i], ids[j] = ids[j], ids[i]
        conn.executemany(f"UPDATE {_table(vocab_name)} SET sort_order = ? WHERE id = ?",
                         list(enumerate(ids)))


# --- delete / merge -------------------------------------------------------------------------

def delete_entry(conn: sqlite3.Connection, vocab_name: str, entry_id: int) -> int:
    """Delete a user entry and its references (pattern tags, pattern sizes and chart rows
    of a size system's sizes, chart columns). Returns the number of patterns affected."""
    with transaction(conn):
        row = _row(conn, vocab_name, entry_id)
        if row["slug"]:
            raise ValidationError(_("Built-in entries can’t be deleted, only hidden."))
        affected = _patterns_using(conn, vocab_name, entry_id)
        conn.execute(f"DELETE FROM {_table(vocab_name)} WHERE id = ?", (entry_id,))
        if vocab_name in TAG_KINDS:
            _reindex(conn, affected)
        return len(affected)


def merge_entries(conn: sqlite3.Connection, vocab_name: str, source_id: int,
                  target_id: int) -> int:
    """Move all references of `source` to `target`, then delete `source` (a built-in
    source is hidden instead, since built-ins can't be deleted). Size charts: where a
    pattern already has a value for the target in the same size, the target's value is
    kept. Returns the number of patterns that used the source."""
    if vocab_name == "size_system":
        raise ValidationError(_("Size systems can’t be merged."))
    with transaction(conn):
        source = _row(conn, vocab_name, source_id)
        _row(conn, vocab_name, target_id)
        if source_id == target_id:
            raise ValidationError(_("Choose a different entry to merge into."), field="target")
        affected = _patterns_using(conn, vocab_name, source_id)
        if vocab_name in TAG_KINDS:
            conn.execute("INSERT OR IGNORE INTO pattern_tags (pattern_id, tag_id) "
                         "SELECT pattern_id, ? FROM pattern_tags WHERE tag_id = ?",
                         (target_id, source_id))
            conn.execute("DELETE FROM pattern_tags WHERE tag_id = ?", (source_id,))
        else:
            conn.execute("UPDATE OR IGNORE pattern_measurements SET measurement_type_id = ? "
                         "WHERE measurement_type_id = ?", (target_id, source_id))
            conn.execute("DELETE FROM pattern_measurements WHERE measurement_type_id = ?",
                         (source_id,))
        if source["slug"]:
            conn.execute(f"UPDATE {_table(vocab_name)} SET is_hidden = 1 WHERE id = ?",
                         (source_id,))
        else:
            conn.execute(f"DELETE FROM {_table(vocab_name)} WHERE id = ?", (source_id,))
        if vocab_name in TAG_KINDS:
            _reindex(conn, affected)
        return len(affected)


# --- sizes of a size system -----------------------------------------------------------------

def _size_row(conn: sqlite3.Connection, system_id: int, size_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM sizes WHERE id = ? AND system_id = ?",
                       (size_id, system_id)).fetchone()
    if row is None:
        raise NotFound(size_id)
    return row


def _clean_label(label: str | None) -> str:
    clean = " ".join((label or "").split())
    if not clean:
        raise ValidationError(_("Enter a size label."), field="label")
    if len(clean) > MAX_SIZE_LABEL_LEN:
        raise ValidationError(_("A size label is too long."), field="label")
    return clean


def _check_new_labels(existing: list[str], labels: list[str]) -> list[str]:
    """Clean new labels; ValidationError on duplicates or too many sizes."""
    seen = {match_key(label) for label in existing}
    out = []
    for label in labels:
        clean = _clean_label(label)
        if match_key(clean) in seen:
            raise ValidationError(_("Size “%(label)s” is already in this system.")
                                  % {"label": clean}, field="label")
        seen.add(match_key(clean))
        out.append(clean)
    if len(existing) + len(out) > MAX_SIZES_PER_SYSTEM:
        raise ValidationError(_("Too many sizes."), field="label")
    return out


def _system_labels(conn: sqlite3.Connection, system_id: int,
                   exclude_id: int | None = None) -> list[str]:
    return [r[0] for r in conn.execute(
        "SELECT label FROM sizes WHERE system_id = ? AND id IS NOT ?", (system_id, exclude_id))]


def add_sizes(conn: sqlite3.Connection, system_id: int, labels: list[str]) -> list[int]:
    """Append sizes to the end of a system."""
    with transaction(conn):
        _row(conn, "size_system", system_id)
        clean = _check_new_labels(_system_labels(conn, system_id), labels)
        if not clean:
            raise ValidationError(_("Enter a size label."), field="label")
        start = conn.execute("SELECT coalesce(max(ordinal), -1) + 1 FROM sizes "
                             "WHERE system_id = ?", (system_id,)).fetchone()[0]
        return [conn.execute("INSERT INTO sizes (system_id, label, ordinal) VALUES (?, ?, ?)",
                             (system_id, label, start + i)).lastrowid
                for i, label in enumerate(clean)]


def rename_size(conn: sqlite3.Connection, system_id: int, size_id: int, label: str) -> None:
    with transaction(conn):
        _size_row(conn, system_id, size_id)
        [clean] = _check_new_labels(_system_labels(conn, system_id, exclude_id=size_id), [label])
        conn.execute("UPDATE sizes SET label = ? WHERE id = ?", (clean, size_id))


def move_size(conn: sqlite3.Connection, system_id: int, size_id: int, offset: int) -> None:
    """Move a size up (-1) or down (+1) within its system; renumbers ordinals."""
    with transaction(conn):
        _size_row(conn, system_id, size_id)
        ids = [r[0] for r in conn.execute("SELECT id FROM sizes WHERE system_id = ? "
                                          "ORDER BY ordinal, id", (system_id,))]
        i = ids.index(size_id)
        j = i + (1 if offset > 0 else -1)
        if 0 <= j < len(ids):
            ids[i], ids[j] = ids[j], ids[i]
        conn.executemany("UPDATE sizes SET ordinal = ? WHERE id = ?", list(enumerate(ids)))


def delete_size(conn: sqlite3.Connection, system_id: int, size_id: int) -> int:
    """Delete a size; it's removed from the patterns that include it and from their
    size charts. A system keeps at least one size. Returns the number of patterns
    affected."""
    with transaction(conn):
        _size_row(conn, system_id, size_id)
        if conn.execute("SELECT count(*) FROM sizes WHERE system_id = ?",
                        (system_id,)).fetchone()[0] <= 1:
            raise ValidationError(_("A size system needs at least one size."), field="label")
        affected = conn.execute("SELECT count(*) FROM pattern_sizes WHERE size_id = ?",
                                (size_id,)).fetchone()[0]
        conn.execute("DELETE FROM pattern_measurements WHERE size_id = ?", (size_id,))
        conn.execute("DELETE FROM pattern_sizes WHERE size_id = ?", (size_id,))
        conn.execute("DELETE FROM sizes WHERE id = ?", (size_id,))
        return affected

