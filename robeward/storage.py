"""Library and staging paths, atomic file writes, hashing and filename sanitization.

Layout (see SPEC §4.1):

    <data_dir>/library/<pattern_id>/files/<file_id>-<sanitized name>.pdf
    <data_dir>/library/<pattern_id>/cover/cover.webp
    <data_dir>/staging/<upload_id>/{file.pdf | cover.webp, meta.json}
    <data_dir>/cache/thumbs/<file_id>/p<page>-<width>.webp

All paths are generated here; user-supplied names only ever end up as a sanitized
final path component.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import secrets
import shutil
import tempfile
import unicodedata
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Any

from robeward.config import Config

CHUNK = 1024 * 1024
MAX_NAME_LEN = 80
STAGED_PDF = "file.pdf"
STAGED_COVER = "cover.webp"
META = "meta.json"

_TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{16,64}")
_ILLEGAL = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
_WINDOWS_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
                     *(f"LPT{i}" for i in range(1, 10))}


class StorageError(Exception):
    """Raised for invalid staging tokens, missing staged files or oversized uploads."""


class UploadTooLarge(StorageError):
    pass


# --- names & hashing ---------------------------------------------------------------------

def sanitize_filename(name: str, max_len: int = MAX_NAME_LEN, default: str = "file") -> str:
    """A filename safe on Windows and Linux: no path parts, no illegal or control
    characters, no reserved device names, no trailing dots/spaces, at most `max_len`
    characters (the extension is kept when truncating)."""
    name = unicodedata.normalize("NFC", name or "")
    name = re.split(r"[/\\]", name)[-1]
    name = _ILLEGAL.sub("_", name)
    name = re.sub(r"\s+", " ", name).strip(" .")
    stem, dot, ext = name.rpartition(".")
    if not dot or not stem or len(ext) > 10:
        stem, ext = name, ""
    stem = stem.strip(" .") or default
    if stem.split(".")[0].upper() in _WINDOWS_RESERVED:
        stem = "_" + stem
    suffix = f".{ext}" if ext else ""
    if len(stem) + len(suffix) > max_len:
        stem = stem[: max(1, max_len - len(suffix))].rstrip(" .") or default
    return stem + suffix


def printable_name(name: str) -> str:
    """A filename as valid Unicode text. Names read from the filesystem that aren't valid
    UTF-8 come with surrogate escapes, which can't be stored in SQLite or JSON; they're
    decoded with replacement characters instead."""
    try:
        name.encode("utf-8")
    except UnicodeEncodeError:
        try:
            return name.encode("utf-8", "surrogateescape").decode("utf-8", "replace")
        except UnicodeEncodeError:
            return name.encode("utf-8", "replace").decode("utf-8")
    return name


def stored_pdf_name(file_id: int, original_filename: str) -> str:
    """`<file_id>-<sanitized original stem>.pdf`, at most MAX_NAME_LEN characters."""
    stem = original_filename
    if stem.lower().endswith(".pdf"):
        stem = stem[:-4]
    prefix = f"{file_id}-"
    safe = sanitize_filename(stem, max_len=MAX_NAME_LEN - len(prefix) - 4, default="pattern")
    return f"{prefix}{safe}.pdf"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(CHUNK):
            h.update(chunk)
    return h.hexdigest()


# --- atomic writes -----------------------------------------------------------------------

def _fsync_dir(path: Path) -> None:
    if os.name != "posix":
        return
    with contextlib.suppress(OSError):
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def atomic_write_stream(src: IO[bytes], dest: Path,
                        max_bytes: int | None = None) -> tuple[int, str]:
    """Copy a stream to `dest` atomically (temp file in the same directory, fsync,
    rename). Returns (size_bytes, sha256). Raises UploadTooLarge past `max_bytes`."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    h = hashlib.sha256()
    size = 0
    fd, tmp_name = tempfile.mkstemp(dir=dest.parent, prefix=".tmp-", suffix=".part")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as out:
            while chunk := src.read(CHUNK):
                size += len(chunk)
                if max_bytes is not None and size > max_bytes:
                    raise UploadTooLarge(f"larger than {max_bytes} bytes")
                h.update(chunk)
                out.write(chunk)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, dest)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    _fsync_dir(dest.parent)
    return size, h.hexdigest()


def atomic_write_bytes(data: bytes, dest: Path) -> None:
    import io

    atomic_write_stream(io.BytesIO(data), dest)


def atomic_copy(src: Path, dest: Path) -> tuple[int, str]:
    """Copy `src` to `dest` atomically; returns (size_bytes, sha256)."""
    with src.open("rb") as f:
        return atomic_write_stream(f, dest)


# --- library paths -----------------------------------------------------------------------

def pattern_dir(config: Config, pattern_id: int) -> Path:
    return config.library_path / str(int(pattern_id))


def pattern_files_dir(config: Config, pattern_id: int) -> Path:
    return pattern_dir(config, pattern_id) / "files"


def cover_path(config: Config, pattern_id: int) -> Path:
    return pattern_dir(config, pattern_id) / "cover" / "cover.webp"


def relative_stored_path(pattern_id: int, file_id: int, original_filename: str) -> str:
    """Value for pattern_files.stored_path (relative to library/, '/' separated)."""
    return f"{int(pattern_id)}/files/{stored_pdf_name(file_id, original_filename)}"


def library_file(config: Config, stored_path: str) -> Path:
    """Absolute path of a stored file; refuses anything that escapes library/."""
    root = config.library_path.resolve()
    path = (root / stored_path).resolve()
    if not path.is_relative_to(root):
        raise StorageError("stored path outside the library")
    return path


def remove_pattern_dir(config: Config, pattern_id: int) -> None:
    shutil.rmtree(pattern_dir(config, pattern_id), ignore_errors=True)


# --- thumbnail cache ---------------------------------------------------------------------

def thumbs_dir(config: Config, file_id: int) -> Path:
    return config.cache_path / "thumbs" / str(int(file_id))


def thumb_path(config: Config, file_id: int, page: int, width: int) -> Path:
    """Cached rendering of 1-based `page` at `width` px."""
    return thumbs_dir(config, file_id) / f"p{int(page)}-{int(width)}.webp"


def remove_thumbs(config: Config, file_ids: Iterable[int]) -> None:
    for fid in file_ids:
        shutil.rmtree(thumbs_dir(config, fid), ignore_errors=True)


# --- staging -----------------------------------------------------------------------------

def new_token() -> str:
    return secrets.token_urlsafe(18)


def staging_dir(config: Config, token: str) -> Path:
    if not isinstance(token, str) or not _TOKEN_RE.fullmatch(token):
        raise StorageError("invalid upload id")
    return config.staging_path / token


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def write_meta(config: Config, token: str, meta: dict[str, Any]) -> None:
    atomic_write_bytes(json.dumps(meta, ensure_ascii=False).encode("utf-8"),
                       staging_dir(config, token) / META)


def read_meta(config: Config, token: str) -> dict[str, Any]:
    """Sidecar metadata of a staged upload; raises StorageError if it doesn't exist."""
    path = staging_dir(config, token) / META
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise StorageError("upload not found") from exc


def stage_stream(config: Config, src: IO[bytes], filename: str,
                 kind: str = "pdf") -> tuple[str, Path, int, str]:
    """Store an uploaded stream in a new staging dir. Returns (token, path, size, sha256).

    The size limit is `config.max_upload_mb`. Metadata is written by the caller
    (after inspecting the file) with `write_meta`.
    """
    token = new_token()
    d = staging_dir(config, token)
    d.mkdir(parents=True)
    dest = d / (STAGED_PDF if kind == "pdf" else STAGED_COVER)
    try:
        size, digest = atomic_write_stream(src, dest, max_bytes=config.max_upload_mb * 1024 * 1024)
    except BaseException:
        shutil.rmtree(d, ignore_errors=True)
        raise
    write_meta(config, token, {"kind": kind, "original_filename": printable_name(filename),
                               "size_bytes": size, "sha256": digest, "created_at": _now()})
    return token, dest, size, digest


def staged_file(config: Config, token: str) -> Path:
    meta = read_meta(config, token)
    path = staging_dir(config, token) / (STAGED_PDF if meta.get("kind") == "pdf"
                                         else STAGED_COVER)
    if not path.is_file():
        raise StorageError("upload not found")
    return path


def discard_staged(config: Config, token: str) -> None:
    with contextlib.suppress(StorageError):
        shutil.rmtree(staging_dir(config, token), ignore_errors=True)
