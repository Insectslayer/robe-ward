"""Patterns (SPEC §5.4, §6.1–§6.8): create, edit, detail, quick actions, multi-select, trash.

Every write keeps ``patterns_fts`` in sync. Saves follow §6.4 step 5: database rows first, files
written, then commit; on failure the written files are removed and the transaction rolls back.

Files and the cover are given as plain, JSON-friendly values:

- new files: ``[{"staged_id": "...", "kind": "pattern", "label": "A0"}, ...]`` (``kind``
  defaults to the staged file's suggested kind);
- changes of existing files (``update``): ``{"add": [new file, ...], "edit": [{"file_id": 3,
  "kind": "other", "label": "..."}], "remove": [file ids], "replace": [{"file_id": 3,
  "staged_id": "..."}]}``;
- the cover: ``None``/``"keep"`` (no change), ``"remove"``, ``{"staged_id": "..."}`` (an
  uploaded image or PDF, also one that isn't imported as a file — "Jen jako náhled"), or
  ``{"file_id": 3}`` (an existing file of the pattern).

Errors: ``ValidationError`` (field → Czech message; file errors under ``files`` and
``file:<staged_id or file_id>``, cover errors under ``cover``), ``staging.MissingUploads``
(staged files gone, e.g. after a restart), ``ConflictError`` (changed meanwhile) and ``NotFound``.
"""

import sqlite3
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal, NotRequired, TypedDict

from robeward import covers, db, filetypes, search, staging, storage, thumbs
from robeward.config import Config
from robeward.models import ConflictError, NotFound, ValidationError, next_timestamp
from robeward.models import files as files_model
from robeward.models import sizes as sizes_model
from robeward.models import tags as tags_model
from robeward.storage import FileJournal

MAX_NAME_LENGTH = 200
BULK_ACTIONS = ("add_tags", "remove_tags", "made", "not_made", "favorite", "not_favorite",
                "trash")


class NewFile(TypedDict):
    staged_id: str
    kind: NotRequired[str]
    label: NotRequired[str | None]


class FileEdit(TypedDict):
    file_id: int
    kind: NotRequired[str]
    label: NotRequired[str | None]


class FileReplace(TypedDict):
    file_id: int
    staged_id: str


class FileChanges(TypedDict, total=False):
    add: list[NewFile]
    edit: list[FileEdit]
    remove: list[int]
    replace: list[FileReplace]


CoverSpec = None | Literal["keep", "remove"] | Mapping[str, Any]


# --- input --------------------------------------------------------------------------------------


@dataclass
class PatternInput:
    """The editable fields of a pattern (form or import row)."""

    name: str = ""
    fabric_notes: str | None = None
    hardware: str | None = None
    notes: str | None = None
    is_made: bool = False
    is_favorite: bool = False
    #: Tag ids of any kind, flat; or ``{kind: [ids]}`` (see ``all_tag_ids``).
    tag_ids: list[int] | dict[str, list[int]] = field(default_factory=list)
    size_ids: list[int] = field(default_factory=list)

    def all_tag_ids(self) -> list[int]:
        ids = self.tag_ids.values() if isinstance(self.tag_ids, dict) else [self.tag_ids]
        return list(dict.fromkeys(int(i) for group in ids for i in group))

    def cleaned(self) -> PatternInput:
        """A copy with whitespace normalised and empty texts as ``None``."""
        return replace(
            self,
            name=" ".join((self.name or "").split()),
            fabric_notes=_text(self.fabric_notes),
            hardware=_text(self.hardware),
            notes=_text(self.notes),
            is_made=bool(self.is_made),
            is_favorite=bool(self.is_favorite),
            tag_ids=self.all_tag_ids(),
            size_ids=list(dict.fromkeys(int(i) for i in self.size_ids)),
        )

    def validate(self) -> dict[str, str]:
        """Field errors in Czech (empty dict = valid)."""
        errors = {}
        name = " ".join((self.name or "").split())
        if not name:
            errors["name"] = "Vyplňte název."
        elif len(name) > MAX_NAME_LENGTH:
            errors["name"] = f"Název může mít nejvýše {MAX_NAME_LENGTH} znaků."
        return errors


def _text(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.replace("\r\n", "\n")
    return value.rstrip() if value.strip() else None


def input_for(conn: sqlite3.Connection, pattern_id: int) -> PatternInput:
    """The current values of a pattern, e.g. to prefill the Edit form."""
    row = get(conn, pattern_id, include_deleted=True)
    if row is None:
        raise NotFound(pattern_id)
    tag_ids = [r[0] for r in conn.execute(
        "SELECT tag_id FROM pattern_tags WHERE pattern_id = ?", (pattern_id,))]
    size_ids = [r[0] for r in conn.execute(
        "SELECT size_id FROM pattern_sizes WHERE pattern_id = ?", (pattern_id,))]
    return PatternInput(row["name"], row["fabric_notes"], row["hardware"], row["notes"],
                        bool(row["is_made"]), bool(row["is_favorite"]), tag_ids, size_ids)


# --- reading ------------------------------------------------------------------------------------


def get(conn: sqlite3.Connection, pattern_id: int, include_deleted: bool = False) -> dict | None:
    """The ``patterns`` row; trashed patterns only with ``include_deleted``."""
    row = conn.execute("SELECT * FROM patterns WHERE id = ?", (pattern_id,)).fetchone()
    if row is None or (row["deleted_at"] is not None and not include_deleted):
        return None
    return dict(row)


def detail(conn: sqlite3.Connection, pattern_id: int, sort: str = "kind",
           include_deleted: bool = False) -> dict | None:
    """Everything the detail page shows, or ``None``.

    ``{"pattern": row, "in_trash": bool, "tags": {kind: [tag]}, "sizes": [{kind, sizes}],
    "size_summary": "EU 34–52", "files": [file] (cover included; ``sort`` "kind" or "name"),
    "cover": file | None}``. Tags and sizes carry ``color`` (slug); files are
    ``files.enrich``-ed.
    """
    pattern = get(conn, pattern_id, include_deleted)
    if pattern is None:
        return None
    sizes = sizes_model.sizes_for_pattern(conn, pattern_id)
    files = files_model.list_files(conn, pattern_id, sort)
    return {
        "pattern": pattern,
        "in_trash": pattern["deleted_at"] is not None,
        "tags": tags_model.tags_by_kind_for_pattern(conn, pattern_id),
        "sizes": sizes,
        "size_summary": sizes_model.summary(sizes),
        "files": files,
        "cover": next((f for f in files if f["kind"] == "cover"), None),
    }


# --- planning file changes ----------------------------------------------------------------------


@dataclass
class _Plan:
    """What a save will do with files, resolved and validated before the transaction."""

    errors: dict[str, str] = field(default_factory=dict)
    add: list[tuple[staging.StagedFile, str, str | None]] = field(default_factory=list)
    edit: list[tuple[dict, str, str | None]] = field(default_factory=list)
    remove: list[dict] = field(default_factory=list)
    replace: list[tuple[dict, staging.StagedFile]] = field(default_factory=list)
    cover: Literal["keep", "remove"] | tuple[bytes, str] = "keep"

    def error(self, key: str, message: str) -> None:
        self.errors.setdefault(key, message)
        self.errors.setdefault("files" if key.startswith("file:") else key, message)


def _staged_ids(files: Iterable[Mapping], changes: Mapping, cover: CoverSpec) -> list[str]:
    ids = [str(f["staged_id"]) for f in files]
    ids += [str(r["staged_id"]) for r in changes.get("replace", [])]
    if isinstance(cover, Mapping) and "staged_id" in cover:
        ids.append(str(cover["staged_id"]))
    return ids


def _plan_new(plan: _Plan, new_files: Iterable[Mapping], staged: dict) -> None:
    seen = set()
    for spec in new_files:
        item = staged[str(spec["staged_id"])]
        if item.id in seen:
            continue
        seen.add(item.id)
        kind = spec.get("kind") or item.suggested_kind
        error = files_model.kind_error(kind, item.original_name, item.type)
        if error:
            plan.error(f"file:{item.id}", error)
        plan.add.append((item, kind, spec.get("label")))


def _plan_existing(plan: _Plan, changes: Mapping, existing: dict[int, dict],
                   staged: dict) -> None:
    """Plan edits, removals and replacements of the pattern's existing files."""
    kinds = {fid: f["kind"] for fid, f in existing.items()}

    def lookup(file_id: Any) -> dict | None:
        row = existing.get(_int(file_id))
        if row is None or row["kind"] == "cover":
            plan.error(f"file:{file_id}", "Soubor u tohoto střihu neexistuje.")
            return None
        return row

    for spec in changes.get("edit", []):
        row = lookup(spec["file_id"])
        if row is None:
            continue
        kind = spec.get("kind") or row["kind"]
        error = files_model.kind_error(kind, row["display_name"], row["type"])
        if error:
            plan.error(f"file:{row['id']}", error)
        kinds[row["id"]] = kind
        plan.edit.append((row, kind, spec.get("label", row["label"])))
    removed = set()
    for file_id in changes.get("remove", []):
        row = lookup(file_id)
        if row is not None and row["id"] not in removed:
            removed.add(row["id"])
            plan.remove.append(row)
    for spec in changes.get("replace", []):
        row = lookup(spec["file_id"])
        if row is None or row["id"] in removed:
            continue
        item = staged[str(spec["staged_id"])]
        error = files_model.kind_error(kinds[row["id"]], item.original_name, item.type)
        if error:
            plan.error(f"file:{row['id']}", error)
        plan.replace.append((row, item))


def _int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _cover_source(cover: CoverSpec, staged: dict, existing: dict[int, dict],
                  replaced: dict[int, staging.StagedFile],
                  config: Config) -> tuple[Path, str, str] | None:
    """(path, type, name) of the cover source, or ``None`` if the spec doesn't name one."""
    if not isinstance(cover, Mapping):
        return None
    if "staged_id" in cover:
        item = staged[str(cover["staged_id"])]
        return item.path, item.type, item.original_name
    row = existing.get(_int(cover.get("file_id")))
    if row is None or row["kind"] == "cover":
        return None
    if row["id"] in replaced:  # the replacement content is what the file will hold
        item = replaced[row["id"]]
        return item.path, item.type, item.original_name
    return files_model.file_abspath(config, row), row["type"], row["original_filename"] or ""


def _plan_cover(plan: _Plan, cover: CoverSpec, staged: dict, existing: dict[int, dict],
                config: Config, cover_optional: bool) -> None:
    if cover in (None, "keep"):
        return
    if cover == "remove":
        plan.cover = "remove"
        return
    replaced = {row["id"]: item for row, item in plan.replace}
    source = _cover_source(cover, staged, existing, replaced, config)
    if source is None or source[1] not in filetypes.COVER_SOURCE_TYPES:
        plan.error("cover", "Náhled lze vytvořit jen z obrázku nebo PDF.")
        return
    if plan.errors:
        return  # don't spend time rendering when the save fails anyway
    path, file_type, name = source
    try:
        plan.cover = (covers.make_cover(path, file_type, name), name)
    except covers.CoverError as exc:
        if not cover_optional:
            plan.error("cover", exc.message)


# --- writing ------------------------------------------------------------------------------------


def _write_links(conn: sqlite3.Connection, pattern_id: int, data: PatternInput) -> None:
    """Replace the pattern's tags and sizes (unknown ids — deleted meanwhile — are ignored)."""
    conn.execute("DELETE FROM pattern_tags WHERE pattern_id = ?", (pattern_id,))
    conn.execute("DELETE FROM pattern_sizes WHERE pattern_id = ?", (pattern_id,))
    conn.executemany(
        "INSERT INTO pattern_tags (pattern_id, tag_id) SELECT ?, id FROM tags WHERE id = ?",
        [(pattern_id, i) for i in data.all_tag_ids()])
    conn.executemany(
        "INSERT INTO pattern_sizes (pattern_id, size_id) SELECT ?, id FROM sizes WHERE id = ?",
        [(pattern_id, int(i)) for i in data.size_ids])


def _apply_files(conn: sqlite3.Connection, config: Config, pattern_id: int, plan: _Plan,
                 journal: FileJournal) -> None:
    for row in plan.remove:
        files_model.remove_file(conn, config, row, journal)
    for row, kind, label in plan.edit:
        conn.execute("UPDATE pattern_files SET kind = ?, label = ? WHERE id = ?",
                     (kind, " ".join((label or "").split()) or None, row["id"]))
    for row, item in plan.replace:
        files_model.replace_with(conn, config, row, item, journal)
    for item, kind, label in plan.add:
        files_model.add_content(conn, config, pattern_id, item, kind, label, journal)
    if plan.cover == "remove":
        covers.remove_cover(conn, config, pattern_id, journal=journal)
    elif isinstance(plan.cover, tuple):
        data, name = plan.cover
        covers.store_cover(conn, config, pattern_id, data, name, journal)


def create(
    conn: sqlite3.Connection,
    config: Config,
    data: PatternInput,
    files: Iterable[NewFile] = (),
    cover: CoverSpec = None,
    *,
    cover_optional: bool = False,
) -> int:
    """Create a pattern with files from the staging area and an optional cover; returns its id.

    With ``cover_optional`` (bulk import) a cover that can't be generated is skipped instead of
    failing the save; check ``detail(...)["cover"]`` to warn. Import markers are the caller's
    business (``staging.mark_imported``).
    """
    files = list(files)
    staged = staging.require_staged(config, _staged_ids(files, {}, cover))
    data = data.cleaned()
    plan = _Plan(errors=data.validate())
    _plan_new(plan, files, staged)
    if isinstance(cover, Mapping) and "file_id" in cover:
        plan.error("cover", "Náhled lze vytvořit jen z nahraného souboru.")
    _plan_cover(plan, cover, staged, {}, config, cover_optional)
    if plan.errors:
        raise ValidationError(plan.errors)
    with files_model.file_transaction(conn) as journal:
        now = db.now()
        cur = conn.execute(
            """
            INSERT INTO patterns (name, fabric_notes, hardware, notes, is_made, is_favorite,
                                  created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (data.name, data.fabric_notes, data.hardware, data.notes, int(data.is_made),
             int(data.is_favorite), now, now),
        )
        pattern_id = int(cur.lastrowid)
        _write_links(conn, pattern_id, data)
        _apply_files(conn, config, pattern_id, plan, journal)
        search.index_pattern(conn, pattern_id)
    return pattern_id


def update(
    conn: sqlite3.Connection,
    config: Config,
    pattern_id: int,
    data: PatternInput,
    expected_updated_at: str | None,
    file_changes: FileChanges | None = None,
    cover_change: CoverSpec = None,
    *,
    cover_optional: bool = False,
) -> str:
    """Save the Edit form; returns the new ``updated_at``.

    Raises ``ConflictError`` if ``updated_at`` isn't ``expected_updated_at`` any more (pass
    ``None`` to skip the check), ``NotFound`` for a missing or trashed pattern.
    """
    current = get(conn, pattern_id)
    if current is None:
        raise NotFound(pattern_id)
    _check_version(current, expected_updated_at)
    changes: Mapping = file_changes or {}
    staged = staging.require_staged(config, _staged_ids(changes.get("add", []), changes,
                                                        cover_change))
    data = data.cleaned()
    plan = _Plan(errors=data.validate())
    existing = {f["id"]: f for f in files_model.list_files(conn, pattern_id)}
    _plan_existing(plan, changes, existing, staged)
    _plan_new(plan, changes.get("add", []), staged)
    _plan_cover(plan, cover_change, staged, existing, config, cover_optional)
    if plan.errors:
        raise ValidationError(plan.errors)
    with files_model.file_transaction(conn) as journal:
        current = get(conn, pattern_id)  # again, inside the write lock
        if current is None:
            raise NotFound(pattern_id)
        _check_version(current, expected_updated_at)
        stamp = next_timestamp(current["updated_at"])
        conn.execute(
            """
            UPDATE patterns SET name = ?, fabric_notes = ?, hardware = ?, notes = ?,
                is_made = ?, is_favorite = ?, updated_at = ?
            WHERE id = ?
            """,
            (data.name, data.fabric_notes, data.hardware, data.notes, int(data.is_made),
             int(data.is_favorite), stamp, pattern_id),
        )
        _write_links(conn, pattern_id, data)
        _apply_files(conn, config, pattern_id, plan, journal)
        search.index_pattern(conn, pattern_id)
    return stamp


def _check_version(current: dict, expected_updated_at: str | None) -> None:
    if expected_updated_at is not None and current["updated_at"] != expected_updated_at:
        raise ConflictError(current["updated_at"])


# --- quick actions ------------------------------------------------------------------------------


def toggle_favorite(conn: sqlite3.Connection, pattern_id: int) -> bool:
    """Flip the favorite flag (new ``updated_at``); returns the new value."""
    with db.transaction(conn):
        current = get(conn, pattern_id)
        if current is None:
            raise NotFound(pattern_id)
        value = not current["is_favorite"]
        conn.execute("UPDATE patterns SET is_favorite = ?, updated_at = ? WHERE id = ?",
                     (int(value), next_timestamp(current["updated_at"]), pattern_id))
    return value


def set_notes(conn: sqlite3.Connection, pattern_id: int, notes: str | None,
              expected_updated_at: str | None) -> str:
    """Save notes from the detail page (§6.2); returns the new ``updated_at``.

    Raises ``ConflictError`` like ``update`` (the caller keeps the typed text).
    """
    with db.transaction(conn):
        current = get(conn, pattern_id)
        if current is None:
            raise NotFound(pattern_id)
        _check_version(current, expected_updated_at)
        stamp = next_timestamp(current["updated_at"])
        conn.execute("UPDATE patterns SET notes = ?, updated_at = ? WHERE id = ?",
                     (_text(notes), stamp, pattern_id))
        search.index_pattern(conn, pattern_id)
    return stamp


def bulk_apply(conn: sqlite3.Connection, ids: Iterable[int], action: str,
               tag_ids: Iterable[int] | None = None) -> list[int]:
    """Apply a multi-select action (§6.1) to the active patterns among ``ids``.

    ``action`` is one of ``BULK_ACTIONS``; ``add_tags``/``remove_tags`` need ``tag_ids``.
    Returns the ids of the patterns that actually changed (e.g. for the trash Undo); they get a
    new ``updated_at`` (``trash`` only sets ``deleted_at``, as in §5) and are re-indexed.
    """
    if action not in BULK_ACTIONS:
        raise ValueError(f"unknown bulk action {action!r}")
    tag_list = [t["id"] for t in tags_model.get_tags(conn, tag_ids or [])]
    if action in ("add_tags", "remove_tags") and not tag_list:
        raise ValueError("tag_ids required")
    pattern_ids = list(dict.fromkeys(int(i) for i in ids))
    changed: list[int] = []
    with db.transaction(conn):
        for pattern_id in pattern_ids:
            row = get(conn, pattern_id)
            if row is not None and _bulk_one(conn, row, action, tag_list):
                changed.append(pattern_id)
                if action != "trash":
                    conn.execute("UPDATE patterns SET updated_at = ? WHERE id = ?",
                                 (next_timestamp(row["updated_at"]), pattern_id))
        if action in ("add_tags", "remove_tags"):
            search.reindex_patterns(conn, changed)
    return changed


_FLAGS = {"made": ("is_made", 1), "not_made": ("is_made", 0),
          "favorite": ("is_favorite", 1), "not_favorite": ("is_favorite", 0)}


def _bulk_one(conn: sqlite3.Connection, row: dict, action: str, tag_ids: list[int]) -> bool:
    pattern_id = row["id"]
    if action == "add_tags":
        cur = conn.executemany(
            "INSERT OR IGNORE INTO pattern_tags (pattern_id, tag_id) VALUES (?, ?)",
            [(pattern_id, t) for t in tag_ids])
        return cur.rowcount > 0
    if action == "remove_tags":
        marks = ",".join("?" * len(tag_ids))
        cur = conn.execute(
            f"DELETE FROM pattern_tags WHERE pattern_id = ? AND tag_id IN ({marks})",
            [pattern_id, *tag_ids])
        return cur.rowcount > 0
    if action == "trash":
        conn.execute("UPDATE patterns SET deleted_at = ? WHERE id = ?", (db.now(), pattern_id))
        return True
    column, value = _FLAGS[action]
    if row[column] == value:
        return False
    conn.execute(f"UPDATE patterns SET {column} = ? WHERE id = ?", (value, pattern_id))
    return True


# --- trash (§6.8) -------------------------------------------------------------------------------


def trash(conn: sqlite3.Connection, pattern_id: int) -> bool:
    """Move a pattern to the trash (sets ``deleted_at`` only); False if not active."""
    with db.transaction(conn):
        cur = conn.execute("UPDATE patterns SET deleted_at = ? WHERE id = ? AND deleted_at IS NULL",
                           (db.now(), pattern_id))
    return cur.rowcount > 0


def restore(conn: sqlite3.Connection, pattern_id: int) -> bool:
    """Take a pattern out of the trash; False if it isn't in the trash."""
    return bool(restore_many(conn, [pattern_id]))


def restore_many(conn: sqlite3.Connection, ids: Iterable[int]) -> list[int]:
    """Restore several patterns (the multi-select Undo); returns the restored ids."""
    restored = []
    with db.transaction(conn):
        for pattern_id in dict.fromkeys(int(i) for i in ids):
            cur = conn.execute(
                "UPDATE patterns SET deleted_at = NULL WHERE id = ? AND deleted_at IS NOT NULL",
                (pattern_id,))
            if cur.rowcount:
                restored.append(pattern_id)
    return restored


def purge(conn: sqlite3.Connection, config: Config, pattern_id: int) -> bool:
    """Delete a pattern in the trash permanently: rows (cascade), index row, its library
    directory and its files' thumbnails. False if the pattern isn't in the trash."""
    with files_model.file_transaction(conn) as journal:
        row = get(conn, pattern_id, include_deleted=True)
        if row is None or row["deleted_at"] is None:
            return False
        file_ids = [r[0] for r in conn.execute(
            "SELECT id FROM pattern_files WHERE pattern_id = ?", (pattern_id,))]
        conn.execute("DELETE FROM patterns WHERE id = ?", (pattern_id,))
        search.remove_pattern(conn, pattern_id)
        pattern_dir = config.library_dir / str(int(pattern_id))
        if storage.is_within(pattern_dir, config.library_dir):
            journal.delete_after_commit(pattern_dir)
        for file_id in file_ids:
            journal.delete_after_commit(thumbs.thumbs_dir(config, file_id))
    return True


def _purge_where(conn: sqlite3.Connection, config: Config, where: str, params: tuple) -> int:
    ids = [r[0] for r in conn.execute(
        f"SELECT id FROM patterns WHERE deleted_at IS NOT NULL AND {where}", params)]
    return sum(purge(conn, config, pattern_id) for pattern_id in ids)


def empty_trash(conn: sqlite3.Connection, config: Config) -> int:
    """Purge every pattern in the trash; returns how many were purged."""
    return _purge_where(conn, config, "1", ())


def purge_expired(conn: sqlite3.Connection, config: Config, days: int) -> int:
    """Purge patterns that have been in the trash for more than ``days`` days."""
    if days <= 0:
        return 0
    cutoff = (datetime.now(UTC) - timedelta(days=days)).isoformat(timespec="seconds")
    return _purge_where(conn, config, "deleted_at < ?", (cutoff,))
