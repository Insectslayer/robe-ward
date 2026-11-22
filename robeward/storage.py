"""File-system helpers: safe names, atomic writes, hashing, staging housekeeping."""

import hashlib
import os
import re
import shutil
import tempfile
import time
import unicodedata
from pathlib import Path

MAX_NAME_LENGTH = 80
_WINDOWS_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}  # fmt: skip
_ILLEGAL = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def sanitize_filename(name: str, default: str = "soubor") -> str:
    """Return a filename that is safe on Linux and Windows.

    Only the last path component is used; illegal characters become ``_``; the result is
    truncated to 80 characters keeping the extension.
    """
    name = name.replace("\\", "/").rsplit("/", 1)[-1]
    name = unicodedata.normalize("NFC", name)
    name = _ILLEGAL.sub("_", name).strip().strip(".")
    name = re.sub(r"\s+", " ", name)
    if not name:
        return default
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    if stem.upper() in _WINDOWS_RESERVED:
        stem = f"_{stem}"
    ext = ext[:10]
    room = MAX_NAME_LENGTH - (len(ext) + 1 if ext else 0)
    stem = stem[:room].rstrip(" .") or default
    return f"{stem}.{ext}" if ext else stem


def sha256_file(path: Path, chunk: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while block := fh.read(chunk):
            digest.update(block)
    return digest.hexdigest()


def atomic_copy(src: Path, dest: Path) -> None:
    """Copy ``src`` to ``dest`` via a temp file in the destination directory, fsync, rename."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=dest.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "wb") as out, open(src, "rb") as inp:
            shutil.copyfileobj(inp, out, 1024 * 1024)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, dest)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def atomic_write_bytes(data: bytes, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=dest.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, dest)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def is_within(path: Path, root: Path) -> bool:
    """True if ``path`` resolves to a location inside ``root``."""
    try:
        path.resolve().relative_to(root.resolve())
    except ValueError:
        return False
    return True


def remove_tree(path: Path) -> None:
    """Delete a directory tree; symlinks are removed, never followed."""
    if path.is_symlink() or path.is_file():
        path.unlink(missing_ok=True)
    elif path.exists():
        shutil.rmtree(path, ignore_errors=True)


def clean_staging(staging_dir: Path, max_age_s: int = 24 * 3600) -> int:
    """Remove staging upload directories older than ``max_age_s``; returns the number removed."""
    if not staging_dir.exists():
        return 0
    cutoff = time.time() - max_age_s
    removed = 0
    for entry in staging_dir.iterdir():
        try:
            if entry.stat(follow_symlinks=False).st_mtime < cutoff:
                remove_tree(entry)
                removed += 1
        except FileNotFoundError:
            continue
    return removed


class FileJournal:
    """File writes that follow a database transaction (SPEC §6.4 step 5, §6.6).

    Files are written (atomically) while the transaction is open; if it fails, ``rollback``
    removes the new files and restores the ones that were overwritten. Deletions are deferred
    until ``commit`` so a failed save never loses data. Use it through
    ``robeward.models.files.file_transaction``.
    """

    def __init__(self) -> None:
        self._written: list[tuple[Path, Path | None]] = []  # (dest, backup of old content)
        self._deferred: list[Path] = []

    def _backup(self, dest: Path) -> Path | None:
        if not dest.exists():
            return None
        backup = dest.with_name(f".bak-{os.getpid()}-{len(self._written)}-{dest.name}")
        os.replace(dest, backup)
        return backup

    def put_file(self, src: Path, dest: Path) -> None:
        """Copy ``src`` to ``dest`` atomically; an existing ``dest`` is kept until commit."""
        self._put(dest, lambda tmp: atomic_copy(src, tmp))

    def put_bytes(self, data: bytes, dest: Path) -> None:
        """Write ``data`` to ``dest`` atomically; an existing ``dest`` is kept until commit."""
        self._put(dest, lambda tmp: atomic_write_bytes(data, tmp))

    def _put(self, dest: Path, write) -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        staged = dest.with_name(f".new-{os.getpid()}-{len(self._written)}-{dest.name}")
        write(staged)  # the slow, fsynced part happens before the old content is moved away
        backup = self._backup(dest)
        self._written.append((dest, backup))
        os.replace(staged, dest)

    def delete_after_commit(self, path: Path) -> None:
        """Remove a file or directory (tree) once the transaction has committed."""
        self._deferred.append(path)

    def rollback(self) -> None:
        for dest, backup in reversed(self._written):
            try:
                if backup is not None:
                    os.replace(backup, dest)
                else:
                    dest.unlink(missing_ok=True)
            except OSError:
                continue
        self._written.clear()
        self._deferred.clear()

    def commit(self) -> None:
        for _dest, backup in self._written:
            if backup is not None:
                backup.unlink(missing_ok=True)
        for path in self._deferred:
            remove_tree(path)
        self._written.clear()
        self._deferred.clear()
