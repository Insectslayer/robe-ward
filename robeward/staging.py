"""The staging area: uploads awaiting save (SPEC §4.1, §6.4, §6.5).

Each upload gets a directory ``<data_dir>/staging/<upload_id>/``::

    meta.json            the inspected files (``StagedFile``) and skipped entries
    files/0000-<name>    a plain upload
    files/0001-<name> …  the unpacked content of an archive (the archive itself isn't kept)
    imported-<n>         import markers: the pattern id a staged file was saved into

A staged file's id is ``<upload_id>`` for a plain upload and ``<upload_id>.<n>`` for the n-th
file of an archive. Ids are validated strictly before they touch the file system. Directories are
removed after 24 h by ``storage.clean_staging`` (at startup), markers included.
"""

import json
import logging
import re
import secrets
import shutil
import sqlite3
import unicodedata
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import IO, Any

from robeward import archives, filetypes, importer, pdf, storage
from robeward.config import Config
from robeward.filetypes import FileType, RejectedFile

log = logging.getLogger(__name__)

_UPLOAD_ID = re.compile(r"[0-9a-f]{32}")
_STAGED_ID = re.compile(r"([0-9a-f]{32})(?:\.([1-9][0-9]{0,5}))?")
_CHUNK = 1024 * 1024
META = "meta.json"

MSG_HIDDEN = "Skrytý nebo systémový soubor."
MSG_EMPTY_ARCHIVE = "Archiv neobsahuje žádné podporované soubory."
SKIP_UNSUPPORTED = "nepodporovaný typ souboru"


class MissingUploads(Exception):
    """Staged files that don't exist (any more), e.g. after the staging cleanup."""

    def __init__(self, staged_ids: list[str]) -> None:
        super().__init__(", ".join(staged_ids))
        self.staged_ids = staged_ids


@dataclass
class StagedFile:
    """An inspected file in the staging area."""

    id: str
    original_name: str  # filename without folders, as uploaded / named in the archive
    rel_path: str  # posix path including folders (archives are folders), sanitized
    path: Path  # content on disk
    type: FileType
    size_bytes: int
    sha256: str
    page_count: int | None = None
    page_width_mm: float | None = None
    page_height_mm: float | None = None
    suggested_kind: str = "other"
    duplicates: list[dict[str, Any]] = field(default_factory=list)

    @property
    def upload_id(self) -> str:
        return self.id.split(".", 1)[0]

    @property
    def paper_size(self) -> str | None:
        if self.page_width_mm is None or self.page_height_mm is None:
            return None
        return pdf.paper_size_name(self.page_width_mm, self.page_height_mm)

    @property
    def can_be_cover(self) -> bool:
        return self.type in filetypes.COVER_SOURCE_TYPES

    def as_dict(self) -> dict[str, Any]:
        """JSON-safe form for the browser (without the server path)."""
        data = asdict(self)
        del data["path"]
        data["type"] = str(self.type)
        data["paper_size"] = self.paper_size
        data["can_be_cover"] = self.can_be_cover
        data["accepted_kinds"] = [k for k in filetypes.FILE_KINDS
                                  if filetypes.accepted_for_kind(k, self.type)]
        return data


@dataclass
class UploadResult:
    """Outcome of one upload: staged files, skipped archive entries, or an error (Czech)."""

    upload_id: str | None = None
    files: list[StagedFile] = field(default_factory=list)
    skipped: list[dict[str, str]] = field(default_factory=list)  # {"name", "reason"}
    error: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "upload_id": self.upload_id,
            "files": [f.as_dict() for f in self.files],
            "skipped": self.skipped,
            "error": self.error,
        }


# --- saving uploads -----------------------------------------------------------------------------


def save_upload(
    config: Config,
    conn: sqlite3.Connection,
    source: IO[bytes] | str | Path,
    original_name: str,
    rel_path: str | None = None,
) -> UploadResult:
    """Store an upload in a new staging directory and inspect it.

    ``source`` is a binary file object or a path (copied, never moved). ``rel_path`` is the
    path within a picked folder (e.g. ``Ella/A0/strih.pdf``); defaults to ``original_name``.
    A plain file becomes one ``StagedFile``; an archive is unpacked and its files get the
    archive's stem as a folder. Rejected or unsupported files don't raise: the result carries
    an ``error`` message (Czech) and nothing is kept.
    """
    name = unicodedata.normalize("NFC", original_name.replace("\\", "/").rsplit("/", 1)[-1])
    name = name.strip() or "soubor"
    raw_parts = archives.path_components(rel_path or name) or [name]
    if any(filetypes.is_hidden_name(p) for p in raw_parts):
        return UploadResult(error=MSG_HIDDEN)
    rel_parts = [storage.sanitize_filename(p) for p in raw_parts]
    upload_id = secrets.token_hex(16)
    upload_dir = config.staging_dir / upload_id
    files_dir = upload_dir / "files"
    files_dir.mkdir(parents=True)
    try:
        result = _save(config, conn, upload_id, files_dir, source, name, rel_parts)
    except RejectedFile as exc:
        result = UploadResult(error=exc.message)
    except BaseException:
        storage.remove_tree(upload_dir)
        raise
    if result.error:
        storage.remove_tree(upload_dir)
        log.info("upload %r rejected: %s", name, result.error)
        return result
    _write_meta(upload_dir, result)
    return result


def _save(config: Config, conn: sqlite3.Connection, upload_id: str, files_dir: Path,
          source: IO[bytes] | str | Path, name: str, rel_parts: list[str]) -> UploadResult:
    target = files_dir / f"0000-{storage.sanitize_filename(name)}"
    _copy_limited(source, target, config.max_upload_bytes)
    file_type = filetypes.sniff(target, name)
    if file_type is None:
        return UploadResult(error=filetypes.MSG_UNSUPPORTED)
    if not filetypes.is_archive(file_type):
        staged = _inspect(conn, upload_id, target, name, "/".join(rel_parts), file_type)
        return UploadResult(upload_id, [staged])
    return _save_archive(config, conn, upload_id, files_dir, target, rel_parts)


def _save_archive(config: Config, conn: sqlite3.Connection, upload_id: str, files_dir: Path,
                  archive: Path, rel_parts: list[str]) -> UploadResult:
    unpack_dir = files_dir / "unpacked"
    unpacked = archives.unpack(archive, unpack_dir, max_bytes=config.max_upload_bytes)
    archive.unlink()
    folder = [*rel_parts[:-1], storage.sanitize_filename(archives.archive_stem(rel_parts[-1]))]
    result = UploadResult(upload_id)
    result.skipped = [{"name": "/".join([*folder, s.name]), "reason": s.reason}
                      for s in unpacked.skipped]
    for extracted in unpacked.files:
        rel = "/".join([*folder, extracted.rel_path])
        member_name = extracted.rel_path.rsplit("/", 1)[-1]
        try:
            file_type = filetypes.sniff(extracted.path, member_name)
        except RejectedFile as exc:
            file_type, reason = None, exc.message
        else:
            reason = SKIP_UNSUPPORTED
        if file_type is None or filetypes.is_archive(file_type):
            result.skipped.append({"name": rel, "reason": reason})
            extracted.path.unlink()
            continue
        staged_id = f"{upload_id}.{len(result.files) + 1}"
        target = files_dir / f"{len(result.files) + 1:04d}-{extracted.path.name.split('-', 1)[1]}"
        extracted.path.rename(target)
        result.files.append(_inspect(conn, staged_id, target, member_name, rel, file_type))
    shutil.rmtree(unpack_dir, ignore_errors=True)
    if not result.files:
        result.error = MSG_EMPTY_ARCHIVE
    return result


def _copy_limited(source: IO[bytes] | str | Path, target: Path, max_bytes: int) -> None:
    """Copy ``source`` to ``target``; ``RejectedFile`` once it grows beyond ``max_bytes``."""
    with open(target, "wb") as out:
        if isinstance(source, (str, Path)):
            with open(source, "rb") as src:
                _copy_stream(src, out, max_bytes)
        else:
            _copy_stream(source, out, max_bytes)


def _copy_stream(src: IO[bytes], out: IO[bytes], max_bytes: int) -> None:
    written = 0
    while chunk := src.read(_CHUNK):
        written += len(chunk)
        if written > max_bytes:
            raise RejectedFile(too_large_message(max_bytes))
        out.write(chunk)


def too_large_message(max_bytes: int) -> str:
    return f"Soubor je příliš velký (nejvýše {max(1, max_bytes // (1024 * 1024))} MB)."


def _inspect(conn: sqlite3.Connection, staged_id: str, path: Path, name: str, rel_path: str,
             file_type: FileType) -> StagedFile:
    info = pdf.inspect(path) if file_type == FileType.PDF else None
    sha = storage.sha256_file(path)
    staged = StagedFile(
        id=staged_id,
        original_name=name,
        rel_path=rel_path,
        path=path,
        type=file_type,
        size_bytes=path.stat().st_size,
        sha256=sha,
        page_count=info.page_count if info else None,
        page_width_mm=info.page_width_mm if info else None,
        page_height_mm=info.page_height_mm if info else None,
        duplicates=find_duplicates(conn, sha),
    )
    staged.suggested_kind = importer.suggest_kind(
        staged.original_name, file_type, staged.page_width_mm, staged.page_height_mm)
    return staged


def find_duplicates(conn: sqlite3.Connection, sha256: str) -> list[dict[str, Any]]:
    """Patterns that already have a file with this hash (covers excluded), one entry each."""
    rows = conn.execute(
        """
        SELECT p.id AS pattern_id, p.name AS pattern_name, p.deleted_at IS NOT NULL AS in_trash
        FROM patterns p
        WHERE p.id IN (SELECT pattern_id FROM pattern_files WHERE sha256 = ? AND kind != 'cover')
        ORDER BY p.name COLLATE LOCALE, p.id
        """,
        (sha256,),
    ).fetchall()
    return [{"pattern_id": r["pattern_id"], "pattern_name": r["pattern_name"],
             "in_trash": bool(r["in_trash"])} for r in rows]


# --- metadata -----------------------------------------------------------------------------------


def _write_meta(upload_dir: Path, result: UploadResult) -> None:
    files = []
    for staged in result.files:
        data = asdict(staged)
        data["path"] = staged.path.relative_to(upload_dir).as_posix()
        data["type"] = str(staged.type)
        files.append(data)
    meta = {"files": files, "skipped": result.skipped}
    storage.atomic_write_bytes(json.dumps(meta, ensure_ascii=False).encode("utf-8"),
                               upload_dir / META)


def _upload_dir(config: Config, upload_id: str) -> Path | None:
    if not _UPLOAD_ID.fullmatch(upload_id):
        return None
    path = config.staging_dir / upload_id
    return path if path.is_dir() and not path.is_symlink() else None


def _read_meta(upload_dir: Path) -> dict[str, Any] | None:
    try:
        return json.loads((upload_dir / META).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _staged_from_meta(upload_dir: Path, data: dict[str, Any]) -> StagedFile | None:
    path = upload_dir / data["path"]
    if not storage.is_within(path, upload_dir) or not path.is_file():
        return None
    return StagedFile(**{**data, "path": path, "type": FileType(data["type"])})


def get_upload(config: Config, upload_id: str) -> UploadResult | None:
    """All staged files of an upload, or ``None`` if the id is invalid or the upload expired."""
    upload_dir = _upload_dir(config, upload_id)
    meta = _read_meta(upload_dir) if upload_dir else None
    if upload_dir is None or meta is None:
        return None
    files = [f for f in (_staged_from_meta(upload_dir, d) for d in meta["files"]) if f]
    return UploadResult(upload_id, files, meta.get("skipped", []))


def get_staged(config: Config, staged_id: str) -> StagedFile | None:
    """A staged file by id, or ``None`` if the id is invalid or the file is gone."""
    match = _STAGED_ID.fullmatch(staged_id or "")
    if not match:
        return None
    upload_dir = _upload_dir(config, match[1])
    meta = _read_meta(upload_dir) if upload_dir else None
    if upload_dir is None or meta is None:
        return None
    for data in meta["files"]:
        if data["id"] == staged_id:
            return _staged_from_meta(upload_dir, data)
    return None


def require_staged(config: Config, staged_ids: list[str]) -> dict[str, StagedFile]:
    """Look up several staged files; raises ``MissingUploads`` listing the missing ones."""
    found = {sid: get_staged(config, sid) for sid in dict.fromkeys(staged_ids)}
    missing = [sid for sid, staged in found.items() if staged is None]
    if missing:
        raise MissingUploads(missing)
    return {sid: staged for sid, staged in found.items() if staged is not None}


# --- import markers (§6.5 "Retrying a commit is safe") ---------------------------------------


def _marker_path(config: Config, staged_id: str) -> Path | None:
    match = _STAGED_ID.fullmatch(staged_id or "")
    if not match:
        return None
    return config.staging_dir / match[1] / f"imported-{match[2] or 0}"


def mark_imported(config: Config, staged_id: str, pattern_id: int) -> None:
    """Record that a staged file was saved into ``pattern_id`` (no-op if the upload is gone)."""
    path = _marker_path(config, staged_id)
    if path is None or not path.parent.is_dir():
        return
    storage.atomic_write_bytes(str(int(pattern_id)).encode(), path)


def imported_pattern(config: Config, staged_id: str) -> int | None:
    """The pattern a staged file was already saved into, if any."""
    path = _marker_path(config, staged_id)
    if path is None:
        return None
    try:
        return int(path.read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        return None
