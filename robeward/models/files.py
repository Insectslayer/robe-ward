"""Pattern files (SPEC §4.1, §5.4): rows, stored paths, adding/replacing content, ZIP download.

Stored files live at ``library/<pattern_id>/files/<file_id>-<sanitized original name>`` with the
extension chosen from the detected type. File writes go through ``file_transaction``: database
rows first, then the files, then commit; on failure the written files are removed again.
"""

import logging
import sqlite3
import time
import zipfile
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from robeward import czech, db, filetypes, pdf, storage, thumbs
from robeward.config import Config
from robeward.filetypes import FileType, RejectedFile
from robeward.models import NotFound, touch_pattern
from robeward.storage import FileJournal

log = logging.getLogger(__name__)

KIND_ORDER = {"instructions": 0, "pattern": 1, "other": 2}
STITCHED_LABEL = "Sešito"
_ZIP_CHUNK = 1024 * 1024


# --- transactions -------------------------------------------------------------------------------


@contextmanager
def file_transaction(conn: sqlite3.Connection) -> Iterator[FileJournal]:
    """A database transaction plus a ``FileJournal`` for the files written in it.

    If the block fails, the transaction is rolled back and the written files are removed (or
    their old content restored); deferred deletions run only after a successful commit.
    """
    journal = FileJournal()
    try:
        with db.transaction(conn):
            yield journal
    except BaseException:
        journal.rollback()
        raise
    journal.commit()


# --- rows ---------------------------------------------------------------------------------------


def get_file(conn: sqlite3.Connection, file_id: int) -> dict | None:
    """A file row plus ``pattern_name`` and ``pattern_deleted_at`` (set = pattern in trash)."""
    row = conn.execute(
        """
        SELECT f.*, p.name AS pattern_name, p.deleted_at AS pattern_deleted_at
        FROM pattern_files f JOIN patterns p ON p.id = f.pattern_id WHERE f.id = ?
        """,
        (file_id,),
    ).fetchone()
    return dict(row) if row else None


def file_abspath(config: Config, row: Mapping[str, Any]) -> Path:
    """Absolute path of a stored file; ``ValueError`` if ``stored_path`` leaves the library."""
    path = config.library_dir / row["stored_path"]
    if not storage.is_within(path, config.library_dir):
        raise ValueError(f"stored path outside the library: {row['stored_path']!r}")
    return path


def file_type(row: Mapping[str, Any]) -> FileType | None:
    """The type of a stored file, from its extension."""
    return filetypes.type_for_path(row["stored_path"])


def display_name(row: Mapping[str, Any]) -> str:
    """The label if set, else the original filename (what lists show and sort by)."""
    return row["label"] or row["original_filename"] or PurePosixPath(row["stored_path"]).name


def enrich(row: Mapping[str, Any]) -> dict:
    """A file row as a dict with ``type``, ``display_name``, ``paper_size`` and type flags."""
    data = dict(row)
    kind = file_type(data)
    data["type"] = str(kind) if kind else None
    data["display_name"] = display_name(data)
    data["is_pdf"] = filetypes.is_pdf(kind)
    data["is_image"] = filetypes.is_image(kind)
    data["is_text"] = filetypes.is_text(kind)
    width, height = data.get("page_width_mm"), data.get("page_height_mm")
    data["paper_size"] = (pdf.paper_size_name(width, height)
                          if width is not None and height is not None else None)
    return data


def sort_files(files: list[dict], sort: str = "kind") -> list[dict]:
    """Sort by kind (instructions, pattern, other) then name, or only by name (§5.4).

    The name is the label if set, else the original filename, in Czech alphabetical order.
    """
    def by_name(f: dict) -> tuple:
        return czech.sort_key(display_name(f)), f["id"]

    if sort == "name":
        return sorted(files, key=by_name)
    return sorted(files, key=lambda f: (KIND_ORDER.get(f["kind"], 9), *by_name(f)))


def list_files(conn: sqlite3.Connection, pattern_id: int, sort: str = "kind") -> list[dict]:
    """The pattern's files (enriched, see ``enrich``), sorted (see ``sort_files``)."""
    rows = conn.execute("SELECT * FROM pattern_files WHERE pattern_id = ?", (pattern_id,))
    return sort_files([enrich(r) for r in rows], sort)


def get_cover(conn: sqlite3.Connection, pattern_id: int) -> dict | None:
    """The row of the file marked as the pattern's cover (§5.6), if any."""
    row = conn.execute("SELECT * FROM pattern_files WHERE pattern_id = ? AND is_cover = 1",
                       (pattern_id,)).fetchone()
    return dict(row) if row else None


def set_cover(conn: sqlite3.Connection, pattern_id: int, file_id: int | None) -> None:
    """Mark one of the pattern's files as its cover; ``None`` = no cover. The caller checks that
    the file is a PDF or an image. Doesn't change the pattern's ``updated_at``."""
    with db.transaction(conn):
        conn.execute("UPDATE pattern_files SET is_cover = 0 WHERE pattern_id = ? AND is_cover = 1",
                     (pattern_id,))
        if file_id is not None:
            conn.execute("UPDATE pattern_files SET is_cover = 1 WHERE id = ? AND pattern_id = ?",
                         (file_id, pattern_id))


def stored_name(file_id: int, original_name: str, file_type: FileType) -> str:
    """``<file_id>-<sanitized name>`` with the extension of the detected type."""
    stem = PurePosixPath(storage.sanitize_filename(original_name)).stem
    return f"{int(file_id)}-{storage.sanitize_filename(stem + filetypes.EXTENSIONS[file_type])}"


# --- content ------------------------------------------------------------------------------------


@dataclass
class FileContent:
    """Inspected content to store (a ``StagedFile`` has the same attributes)."""

    path: Path
    original_name: str
    type: FileType
    size_bytes: int
    sha256: str
    page_count: int | None = None
    page_width_mm: float | None = None
    page_height_mm: float | None = None


def inspect_content(path: str | Path, original_name: str) -> FileContent:
    """Sniff, hash and inspect a file; ``RejectedFile`` if it isn't a storable type."""
    path = Path(path)
    kind = filetypes.sniff(path, original_name)
    if kind is None or filetypes.is_archive(kind):
        raise RejectedFile(filetypes.MSG_UNSUPPORTED)
    info = pdf.inspect(path) if kind == FileType.PDF else None
    return FileContent(
        path=path, original_name=original_name, type=kind, size_bytes=path.stat().st_size,
        sha256=storage.sha256_file(path),
        page_count=info.page_count if info else None,
        page_width_mm=info.page_width_mm if info else None,
        page_height_mm=info.page_height_mm if info else None,
    )


def kind_error(kind: str, name: str, file_type: str) -> str | None:
    """Czech message if a file of ``file_type`` can't be stored as ``kind``, else ``None``."""
    if kind not in filetypes.FILE_KINDS:
        return f"Neplatný druh souboru „{name}“."
    if not filetypes.accepted_for_kind(kind, file_type):
        return (f"Soubor „{name}“ nelze uložit jako {filetypes.KIND_LABELS[kind]} "
                f"(povolené typy: {filetypes.accepted_labels(kind)}).")
    return None


def add_content(conn: sqlite3.Connection, config: Config, pattern_id: int, content: Any,
                kind: str, label: str | None, journal: FileJournal) -> int:
    """Insert a file row for ``content`` (``FileContent`` or ``StagedFile``) and write the file
    through ``journal``. The caller checks the kind and holds a ``file_transaction``."""
    with db.transaction(conn):
        cur = conn.execute(
            """
            INSERT INTO pattern_files
                (pattern_id, kind, label, original_filename, stored_path, sha256, size_bytes,
                 page_count, page_width_mm, page_height_mm, added_at)
            VALUES (?, ?, ?, ?, '', ?, ?, ?, ?, ?, ?)
            """,
            (pattern_id, kind, _clean_label(label), content.original_name, content.sha256,
             content.size_bytes, content.page_count, content.page_width_mm,
             content.page_height_mm, db.now()),
        )
        file_id = int(cur.lastrowid)
        name = stored_name(file_id, content.original_name, content.type)
        stored = f"{int(pattern_id)}/files/{name}"
        conn.execute("UPDATE pattern_files SET stored_path = ? WHERE id = ?", (stored, file_id))
        journal.put_file(Path(content.path), config.library_dir / stored)
    return file_id


def add_staged_file(conn: sqlite3.Connection, config: Config, pattern_id: int, staged: Any,
                    kind: str, label: str | None = None, *,
                    journal: FileJournal | None = None) -> int:
    """Add a staged file to a pattern as ``kind``; returns the new file id.

    Raises ``RejectedFile`` if the type isn't accepted for the kind. Doesn't touch
    ``updated_at`` (``patterns.update`` does).
    """
    error = kind_error(kind, staged.original_name, staged.type)
    if error:
        raise RejectedFile(error)
    if journal is None:
        with file_transaction(conn) as own:
            return add_content(conn, config, pattern_id, staged, kind, label, own)
    return add_content(conn, config, pattern_id, staged, kind, label, journal)


def add_file(conn: sqlite3.Connection, config: Config, pattern_id: int, source_path: str | Path,
             original_name: str, kind: str = "pattern", label: str | None = None) -> int:
    """Validate a file and add it to a pattern (e.g. a stitched PDF, §9.3 ``add``).

    Raises ``RejectedFile`` for invalid content and ``NotFound`` for a missing or trashed
    pattern. Updates the pattern's ``updated_at``; returns the new file id.
    """
    content = inspect_content(source_path, original_name)
    error = kind_error(kind, original_name, content.type)
    if error:
        raise RejectedFile(error)
    with file_transaction(conn) as journal:
        _require_active_pattern(conn, pattern_id)
        file_id = add_content(conn, config, pattern_id, content, kind, label, journal)
        touch_pattern(conn, pattern_id)
    return file_id


def _require_active_pattern(conn: sqlite3.Connection, pattern_id: int) -> None:
    row = conn.execute("SELECT deleted_at FROM patterns WHERE id = ?", (pattern_id,)).fetchone()
    if row is None or row["deleted_at"] is not None:
        raise NotFound(pattern_id)


def replace_with(conn: sqlite3.Connection, config: Config, row: Mapping[str, Any], content: Any,
                 journal: FileJournal) -> None:
    """Put new content into an existing file (§6.6 "Nahradit soubor", §9.3 ``replace``).

    Keeps id, kind, label and the cover mark (unless the new content is a text); recalculates
    name, hash, size and pages; renames the stored file if the extension changes; drops its
    thumbnails after commit. The caller checks the kind.
    """
    old_stored = row["stored_path"]
    new_ext = filetypes.EXTENSIONS[content.type]
    stored = str(PurePosixPath(old_stored).with_suffix(new_ext))
    with db.transaction(conn):
        conn.execute(
            """
            UPDATE pattern_files SET original_filename = ?, stored_path = ?, sha256 = ?,
                size_bytes = ?, page_count = ?, page_width_mm = ?, page_height_mm = ?,
                is_cover = is_cover AND ?
            WHERE id = ?
            """,
            (content.original_name, stored, content.sha256, content.size_bytes,
             content.page_count, content.page_width_mm, content.page_height_mm,
             content.type in filetypes.COVER_SOURCE_TYPES, row["id"]),
        )
        journal.put_file(Path(content.path), config.library_dir / stored)
    if stored != old_stored:
        journal.delete_after_commit(config.library_dir / old_stored)
    journal.delete_after_commit(thumbs.thumbs_dir(config, row["id"]))


def replace_content(conn: sqlite3.Connection, config: Config, file_id: int,
                    source_path: str | Path, original_name: str) -> dict:
    """Replace a file's content with ``source_path`` (validated like an upload).

    Raises ``NotFound`` for a missing file or a file of a trashed pattern, and
    ``RejectedFile`` for invalid content or a type the file's kind doesn't accept. Updates the
    pattern's ``updated_at``; returns the updated row.
    """
    content = inspect_content(source_path, original_name)
    with file_transaction(conn) as journal:
        row = get_file(conn, file_id)
        if row is None or row["pattern_deleted_at"] is not None:
            raise NotFound(file_id)
        error = kind_error(row["kind"], original_name, content.type)
        if error:
            raise RejectedFile(error)
        replace_with(conn, config, row, content, journal)
        touch_pattern(conn, row["pattern_id"])
    updated = get_file(conn, file_id)
    assert updated is not None
    return updated


def remove_file(conn: sqlite3.Connection, config: Config, row: Mapping[str, Any],
                journal: FileJournal) -> None:
    """Delete a file row now and its stored file and thumbnails after commit."""
    with db.transaction(conn):
        conn.execute("DELETE FROM pattern_files WHERE id = ?", (row["id"],))
    journal.delete_after_commit(config.library_dir / row["stored_path"])
    journal.delete_after_commit(thumbs.thumbs_dir(config, row["id"]))


def _clean_label(label: str | None) -> str | None:
    cleaned = " ".join((label or "").split())
    return cleaned or None


# --- ZIP download (§6.2 "Stáhnout vše") ---------------------------------------------------------


class _Sink:
    """A write-only, non-seekable stream collecting the ZIP bytes between yields."""

    def __init__(self) -> None:
        self._chunks: list[bytes] = []

    def write(self, data: bytes) -> int:
        self._chunks.append(bytes(data))
        return len(data)

    def flush(self) -> None:
        pass

    def take(self) -> bytes:
        data = b"".join(self._chunks)
        self._chunks.clear()
        return data


def zip_filename(pattern_name: str) -> str:
    """Download name of the ZIP: the pattern name, sanitized."""
    return storage.sanitize_filename(f"{pattern_name}.zip", default="strih.zip")


def _unique(name: str, taken: set[str]) -> str:
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    candidate, n = name, 1
    while candidate.casefold() in taken:
        n += 1
        candidate = f"{stem} ({n}).{ext}" if ext else f"{stem} ({n})"
    taken.add(candidate.casefold())
    return candidate


def zip_entries(conn: sqlite3.Connection, config: Config,
                pattern_id: int) -> list[tuple[str, Path]]:
    """(name in the ZIP, path on disk) for every stored file of the pattern that exists."""
    taken: set[str] = set()
    entries = []
    for row in list_files(conn, pattern_id):
        path = file_abspath(config, row)
        if not path.is_file():
            log.warning("file %s of pattern %s is missing on disk: %s", row["id"], pattern_id, path)
            continue
        original = row["original_filename"] or PurePosixPath(row["stored_path"]).name
        entries.append((_unique(storage.sanitize_filename(original), taken), path))
    return entries


def iter_zip(conn: sqlite3.Connection, config: Config, pattern_id: int) -> Iterator[bytes]:
    """Chunks of a ZIP of all the pattern's files, built on the fly without a temp file.

    Entries are stored uncompressed with UTF-8 names (original filenames, " (2)" on
    clashes). The file list is read immediately, so the connection may be
    closed before the returned generator is consumed (e.g. by a ``StreamingResponse``).
    """
    return _generate_zip(zip_entries(conn, config, pattern_id))


def _generate_zip(entries: list[tuple[str, Path]]) -> Iterator[bytes]:
    sink = _Sink()
    with zipfile.ZipFile(sink, "w", zipfile.ZIP_STORED) as zf:
        for name, path in entries:
            stat = path.stat()
            info = zipfile.ZipInfo(name, time.localtime(max(stat.st_mtime, 315532800))[:6])
            info.compress_type = zipfile.ZIP_STORED
            info.external_attr = 0o644 << 16
            with open(path, "rb") as src, zf.open(info, "w",
                                                   force_zip64=stat.st_size >= 2**31) as dest:
                while chunk := src.read(_ZIP_CHUNK):
                    dest.write(chunk)
                    if data := sink.take():
                        yield data
            if data := sink.take():
                yield data
    yield sink.take()
