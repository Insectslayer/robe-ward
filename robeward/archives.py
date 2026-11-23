"""Unpacking ZIP and TAR archives into the staging area (SPEC §6.4.3, §10).

An archive is treated as a folder. Entry names are only used to derive *relative paths* made of
sanitized components; files are written under generated names (``0001-<name>``) directly in the
destination directory, so no entry can escape it. Symlinks, hard links and device entries are
skipped, and so are hidden and system files. Nested archives are unpacked as folders named after
the archive (without extension), at most ``max_depth`` levels deep.

Limits apply per outermost archive, including the archives inside it: the unpacked size (checked
while streaming, so a "zip bomb" stops at the limit) and the number of entries. Breaking a limit,
an encrypted archive or a corrupt one raises ``RejectedFile``; the caller removes the destination.
"""

import lzma
import re
import stat
import tarfile
import zipfile
import zlib
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import IO, NamedTuple

from robeward import filetypes, storage
from robeward.filetypes import FileType, RejectedFile

MAX_ENTRIES = 1000
MAX_DEPTH = 3
_CHUNK = 1024 * 1024
_UTF8_FLAG = 0x800
_ENCRYPTED_FLAG = 0x1

MSG_ENCRYPTED = "Archiv je zašifrovaný, nelze ho rozbalit."
MSG_CORRUPT = "Archiv je poškozený nebo ho nelze rozbalit."
SKIP_HIDDEN = "skrytý nebo systémový soubor"
SKIP_LINK = "odkaz nebo zvláštní soubor"
SKIP_UNSAFE = "neplatná cesta v archivu"
SKIP_TOO_DEEP = "archiv je vnořený příliš hluboko"
SKIP_COMPRESSION = "nepodporovaná komprese"

_ARCHIVE_SUFFIXES = (".tar.gz", ".tar.bz2", ".tar.xz", ".tgz", ".tbz2", ".tbz", ".txz", ".zip",
                     ".tar")


class ExtractedFile(NamedTuple):
    rel_path: str  # posix path inside the archive, nested archives as folders
    path: Path  # where the content was written


class Skipped(NamedTuple):
    name: str  # posix path inside the archive
    reason: str  # Czech


@dataclass
class UnpackResult:
    files: list[ExtractedFile] = field(default_factory=list)
    skipped: list[Skipped] = field(default_factory=list)


def archive_stem(name: str) -> str:
    """Folder name for an archive: its filename without the (double) extension."""
    base = name.replace("\\", "/").rsplit("/", 1)[-1]
    lower = base.lower()
    for suffix in _ARCHIVE_SUFFIXES:
        if lower.endswith(suffix) and len(base) > len(suffix):
            return base[: -len(suffix)]
    return PurePosixPath(base).stem or base


def path_components(name: str) -> list[str] | None:
    """Raw path components of an entry name, or ``None`` if it tries to go up (``..``).

    Leading slashes, drive letters and ``.`` components are dropped. The components still need
    ``storage.sanitize_filename`` before use.
    """
    parts = [p for p in re.split(r"[/\\]+", name) if p not in ("", ".")]
    if any(p == ".." for p in parts):
        return None
    if parts and re.fullmatch(r"[A-Za-z]:", parts[0]):
        parts = parts[1:]
    return parts


def unpack(
    archive_path: str | Path,
    dest_dir: str | Path,
    *,
    max_bytes: int,
    max_entries: int = MAX_ENTRIES,
    max_depth: int = MAX_DEPTH,
) -> UnpackResult:
    """Unpack the archive at ``archive_path`` into ``dest_dir`` (created if needed).

    Returns the extracted files with their relative paths and the skipped entries with reasons.
    Raises ``RejectedFile`` if the archive is encrypted or corrupt, or a limit is exceeded.
    """
    archive_path = Path(archive_path)
    kind = filetypes.archive_type(archive_path)
    if kind is None:
        raise RejectedFile(MSG_CORRUPT)
    unpacker = _Unpacker(Path(dest_dir), max_bytes, max_entries, max_depth)
    unpacker.dest.mkdir(parents=True, exist_ok=True)
    unpacker.unpack(archive_path, kind, prefix=(), depth=1)
    return unpacker.result


# --- entries ------------------------------------------------------------------------------------


@dataclass
class _Entry:
    name: str
    kind: str  # "file", "dir", "link" (symlinks, hard links, devices …) or "unsupported"
    open: Callable[[], AbstractContextManager[IO[bytes]]] | None = None


def _zip_name(info: zipfile.ZipInfo) -> str:
    """Entry name; names without the UTF-8 flag were decoded as CP852 by ``zipfile``.

    Some tools write UTF-8 names without setting the flag; such names are recognised because
    their raw bytes decode as UTF-8 (which CP852 text with diacritics practically never does).
    """
    if info.flag_bits & _UTF8_FLAG:
        return info.filename
    raw = info.filename.encode("cp852")
    if raw.isascii():
        return info.filename
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return info.filename


def _iter_zip(path: Path) -> Iterator[_Entry]:
    with zipfile.ZipFile(path, metadata_encoding="cp852") as zf:
        for info in zf.infolist():
            name = _zip_name(info)
            mode = info.external_attr >> 16
            if info.is_dir():
                yield _Entry(name, "dir")
            elif stat.S_IFMT(mode) not in (0, stat.S_IFREG):
                # Only entries that declare another file type (symlink, device …) are skipped;
                # many tools store just permission bits without a type.
                yield _Entry(name, "link")
            elif info.flag_bits & _ENCRYPTED_FLAG:
                raise RejectedFile(MSG_ENCRYPTED)
            elif info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED,
                                            zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA):
                yield _Entry(name, "unsupported")
            else:
                yield _Entry(name, "file", lambda info=info: zf.open(info))


def _iter_tar(path: Path) -> Iterator[_Entry]:
    with tarfile.open(path, "r:*", errors="replace") as tf:
        for member in tf:  # streams: members are read one by one
            if member.isdir():
                yield _Entry(member.name, "dir")
            elif not member.isreg():
                yield _Entry(member.name, "link")
            else:
                yield _Entry(member.name, "file", lambda m=member: _tar_stream(tf, m))


def _tar_stream(tf: tarfile.TarFile, member: tarfile.TarInfo) -> AbstractContextManager[IO[bytes]]:
    stream = tf.extractfile(member)
    if stream is None:  # pragma: no cover - only for non-regular members, filtered above
        raise RejectedFile(MSG_CORRUPT)
    return stream


# Errors of a corrupt archive (gzip and bz2 raise OSError).
_READ_ERRORS = (zipfile.BadZipFile, tarfile.TarError, zlib.error, lzma.LZMAError, EOFError,
                OSError)


# --- unpacking ----------------------------------------------------------------------------------


class _Unpacker:
    def __init__(self, dest: Path, max_bytes: int, max_entries: int, max_depth: int) -> None:
        self.dest = dest
        self.max_bytes = max_bytes
        self.max_entries = max_entries
        self.max_depth = max_depth
        self.bytes_used = 0
        self.entries = 0
        self.counter = 0
        self.result = UnpackResult()

    def unpack(self, path: Path, kind: FileType, prefix: tuple[str, ...], depth: int) -> None:
        entries = _iter_zip(path) if kind == FileType.ZIP else _iter_tar(path)
        try:
            for entry in entries:
                self._entry(entry, prefix, depth)
        except RejectedFile:
            raise
        except _READ_ERRORS as exc:
            raise RejectedFile(MSG_CORRUPT) from exc

    def _entry(self, entry: _Entry, prefix: tuple[str, ...], depth: int) -> None:
        self.entries += 1
        if self.entries > self.max_entries:
            raise RejectedFile(
                f"Archiv obsahuje příliš mnoho položek (nejvýše {self.max_entries}).")
        if entry.kind == "dir":
            return
        raw_parts = path_components(entry.name)
        if not raw_parts:
            self._skip(prefix, entry.name, SKIP_UNSAFE)
            return
        rel = (*prefix, *(storage.sanitize_filename(p) for p in raw_parts))
        if any(filetypes.is_hidden_name(p) for p in raw_parts):
            self._skip(prefix, "/".join(raw_parts), SKIP_HIDDEN)
        elif entry.kind == "link":
            self._skip(prefix, "/".join(raw_parts), SKIP_LINK)
        elif entry.kind == "unsupported":
            self._skip(prefix, "/".join(raw_parts), SKIP_COMPRESSION)
        else:
            assert entry.open is not None
            self._extract(entry.open, rel, depth)

    def _extract(self, opener: Callable, rel: tuple[str, ...], depth: int) -> None:
        self.counter += 1
        target = self.dest / f"{self.counter:04d}-{rel[-1]}"
        written = 0
        with opener() as src, open(target, "wb") as out:
            while chunk := src.read(_CHUNK):
                written += len(chunk)
                self._charge(len(chunk))
                out.write(chunk)
        nested = filetypes.archive_type(target)
        if nested is None:
            self.result.files.append(ExtractedFile("/".join(rel), target))
            return
        if depth >= self.max_depth:
            self._skip(rel, None, SKIP_TOO_DEEP)
        else:
            folder = storage.sanitize_filename(archive_stem(rel[-1]))
            self.unpack(target, nested, (*rel[:-1], folder), depth + 1)
        # The nested archive itself isn't kept; only its unpacked content counts.
        target.unlink()
        self.bytes_used -= written

    def _charge(self, size: int) -> None:
        self.bytes_used += size
        if self.bytes_used > self.max_bytes:
            limit_mb = max(1, self.max_bytes // (1024 * 1024))
            raise RejectedFile(f"Rozbalený obsah archivu je větší než {limit_mb} MB.")

    def _skip(self, rel: tuple[str, ...], raw_name: str | None, reason: str) -> None:
        name = "/".join(rel) if raw_name is None else "/".join((*rel, raw_name))
        self.result.skipped.append(Skipped(name, reason))
