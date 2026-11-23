"""File type detection by content (SPEC §5.4, §10).

The type of an uploaded file is sniffed from its content, never taken from the extension; the only
exception is text, which is recognised by the original extension (``.txt``/``.md``) and must then
decode as UTF-8 or Windows-1250 and contain no NUL bytes. The extension of a stored file is chosen
from the detected type (``EXTENSIONS``), so ``type_for_path`` can tell stored files apart.

``sniff`` returns ``None`` for unsupported files and raises ``RejectedFile`` (with a Czech message
for the user) for files that look like a supported type but are broken.
"""

import codecs
import tarfile
import warnings
from enum import StrEnum
from pathlib import Path, PurePosixPath

from PIL import Image


class RejectedFile(Exception):
    """A file that can't be accepted; ``exc.message`` is shown to the user (Czech)."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class FileType(StrEnum):
    PDF = "pdf"
    JPEG = "jpeg"
    PNG = "png"
    WEBP = "webp"
    TXT = "txt"
    MD = "md"
    ZIP = "zip"
    TAR = "tar"


IMAGE_TYPES = frozenset({FileType.JPEG, FileType.PNG, FileType.WEBP})
TEXT_TYPES = frozenset({FileType.TXT, FileType.MD})
ARCHIVE_TYPES = frozenset({FileType.ZIP, FileType.TAR})
#: Types a cover can be generated from (§5.6).
COVER_SOURCE_TYPES = frozenset({FileType.PDF, *IMAGE_TYPES})
_DOCUMENT_TYPES = frozenset({FileType.PDF, *IMAGE_TYPES, *TEXT_TYPES})

#: File kinds (§5.4) and the uploaded types they accept. The cover is always generated (WebP).
ACCEPTED_TYPES_BY_KIND: dict[str, frozenset[FileType]] = {
    "cover": frozenset(),
    "instructions": _DOCUMENT_TYPES,
    "pattern": frozenset({FileType.PDF}),
    "other": _DOCUMENT_TYPES,
}
#: File kinds the user can pick for a file (the cover has its own field).
FILE_KINDS = ("instructions", "pattern", "other")
#: Czech names of the file kinds.
KIND_LABELS = {
    "cover": "Náhled",
    "instructions": "Návod",
    "pattern": "Střih",
    "other": "Ostatní",
}

#: Extension of the stored file per type (archives are never stored).
EXTENSIONS: dict[FileType, str] = {
    FileType.PDF: ".pdf",
    FileType.JPEG: ".jpg",
    FileType.PNG: ".png",
    FileType.WEBP: ".webp",
    FileType.TXT: ".txt",
    FileType.MD: ".md",
}
_TYPE_BY_EXTENSION = {ext: t for t, ext in EXTENSIONS.items()} | {".jpeg": FileType.JPEG}

#: Media types for serving stored files (text gets ``; charset=`` from ``read_text``).
MEDIA_TYPES: dict[FileType, str] = {
    FileType.PDF: "application/pdf",
    FileType.JPEG: "image/jpeg",
    FileType.PNG: "image/png",
    FileType.WEBP: "image/webp",
    FileType.TXT: "text/plain",
    FileType.MD: "text/markdown",
}

#: Short Czech names of the types, for messages and the UI.
TYPE_LABELS: dict[FileType, str] = {
    FileType.PDF: "PDF",
    FileType.JPEG: "JPEG",
    FileType.PNG: "PNG",
    FileType.WEBP: "WebP",
    FileType.TXT: "text",
    FileType.MD: "Markdown",
    FileType.ZIP: "ZIP",
    FileType.TAR: "TAR",
}

_TEXT_EXTENSIONS = {".txt": FileType.TXT, ".md": FileType.MD, ".markdown": FileType.MD}
_HIDDEN_NAMES = {"thumbs.db", "desktop.ini", "__macosx"}
_HEAD_BYTES = 1024
_CHUNK = 1024 * 1024

MSG_UNSUPPORTED = "Nepodporovaný typ souboru."
MSG_BAD_IMAGE = "Obrázek je poškozený nebo ho nelze načíst."
MSG_BAD_TEXT_ENCODING = "Textový soubor není v kódování UTF-8 ani Windows-1250."
MSG_BINARY_TEXT = "Textový soubor obsahuje binární data."


# --- helpers on types ---------------------------------------------------------------------------


def is_pdf(file_type: str | None) -> bool:
    return file_type == FileType.PDF


def is_image(file_type: str | None) -> bool:
    return file_type in IMAGE_TYPES


def is_text(file_type: str | None) -> bool:
    return file_type in TEXT_TYPES


def is_archive(file_type: str | None) -> bool:
    return file_type in ARCHIVE_TYPES


def type_for_path(path: str | Path) -> FileType | None:
    """Type of a *stored* file, from the extension the app gave it."""
    return _TYPE_BY_EXTENSION.get(PurePosixPath(str(path)).suffix.lower())


def accepted_for_kind(kind: str, file_type: str | None) -> bool:
    return file_type in ACCEPTED_TYPES_BY_KIND.get(kind, frozenset())


def accepted_labels(kind: str) -> str:
    """Czech list of the types accepted for ``kind``, e.g. "PDF, JPEG, PNG, WebP, text"."""
    types = ACCEPTED_TYPES_BY_KIND.get(kind, frozenset())
    return ", ".join(TYPE_LABELS[t] for t in FileType if t in types)


def is_hidden_name(name: str) -> bool:
    """True for hidden or system files and folders (``.DS_Store``, ``._x``, ``Thumbs.db`` …)."""
    return name.startswith(".") or name.casefold() in _HIDDEN_NAMES


def is_hidden_path(rel_path: str) -> bool:
    """True if any component of a ``/``-separated path is hidden or a system file."""
    return any(is_hidden_name(part) for part in rel_path.split("/") if part)


# --- sniffing -----------------------------------------------------------------------------------


def sniff(path: str | Path, original_name: str) -> FileType | None:
    """Detect the type of ``path`` from its content.

    Returns ``None`` for unsupported files. Raises ``RejectedFile`` for a file that looks like a
    supported type but can't be read (broken or encrypted PDF, undecodable image or text).
    Archives are only recognised here, not opened.
    """
    path = Path(path)
    with open(path, "rb") as fh:
        head = fh.read(_HEAD_BYTES)
    # Archives first: an uncompressed PDF stored in a ZIP or TAR puts "%PDF-" into the first
    # kilobyte, and PDFium would happily open the embedded document.
    if head.startswith((b"PK\x03\x04", b"PK\x05\x06")):
        return FileType.ZIP
    if _looks_like_tar(path, head):
        return FileType.TAR
    if b"%PDF-" in head:
        _check_pdf(path)
        return FileType.PDF
    image_type = _image_magic(head)
    if image_type is not None:
        _check_image(path, image_type)
        return image_type
    text_type = _TEXT_EXTENSIONS.get(PurePosixPath(original_name.replace("\\", "/")).suffix.lower())
    if text_type is not None:
        detect_text_encoding(path)
        return text_type
    return None


def archive_type(path: str | Path) -> FileType | None:
    """``ZIP`` or ``TAR`` if ``path`` is an archive (by content), else ``None``."""
    path = Path(path)
    with open(path, "rb") as fh:
        head = fh.read(_HEAD_BYTES)
    if head.startswith((b"PK\x03\x04", b"PK\x05\x06")):
        return FileType.ZIP
    if _looks_like_tar(path, head):
        return FileType.TAR
    return None


def _check_pdf(path: Path) -> None:
    from robeward import pdf  # pdf imports RejectedFile from this module

    pdf.inspect(path)


def _image_magic(head: bytes) -> FileType | None:
    if head.startswith(b"\xff\xd8\xff"):
        return FileType.JPEG
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return FileType.PNG
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return FileType.WEBP
    return None


_PIL_FORMATS = {FileType.JPEG: "JPEG", FileType.PNG: "PNG", FileType.WEBP: "WEBP"}


def _check_image(path: Path, image_type: FileType) -> None:
    """Make sure Pillow can decode the whole image (cheaply: JPEGs at a reduced scale)."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(path) as im:
                if im.format != _PIL_FORMATS[image_type]:
                    raise RejectedFile(MSG_BAD_IMAGE)
                im.verify()
            with Image.open(path) as im:
                if image_type == FileType.JPEG:
                    im.draft("RGB", (max(1, im.width // 8), max(1, im.height // 8)))
                im.load()
    except RejectedFile:
        raise
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError,
            Image.DecompressionBombWarning) as exc:
        raise RejectedFile(MSG_BAD_IMAGE) from exc


def _looks_like_tar(path: Path, head: bytes) -> bool:
    compressed = head.startswith((b"\x1f\x8b", b"BZh", b"\xfd7zXZ\x00"))
    if not compressed and head[257:262] != b"ustar":
        return False
    try:
        return tarfile.is_tarfile(path)
    except (OSError, EOFError, tarfile.TarError):
        return False


# --- text ---------------------------------------------------------------------------------------


def detect_text_encoding(path: str | Path) -> str:
    """Return ``"utf-8"`` or ``"windows-1250"`` for a text file; raise ``RejectedFile`` otherwise.

    The whole file is checked (streamed): it must decode completely and contain no NUL bytes.
    """
    for encoding in ("utf-8", "windows-1250"):
        decoder = codecs.getincrementaldecoder(encoding)()
        try:
            with open(path, "rb") as fh:
                while chunk := fh.read(_CHUNK):
                    if b"\x00" in chunk:
                        raise RejectedFile(MSG_BINARY_TEXT)
                    decoder.decode(chunk)
            decoder.decode(b"", final=True)
        except UnicodeDecodeError:
            continue
        return encoding
    raise RejectedFile(MSG_BAD_TEXT_ENCODING)


def read_text(path: str | Path, limit_bytes: int = 1_000_000) -> tuple[str, str, bool]:
    """Read a stored text file for preview.

    Returns ``(text, encoding, truncated)``: at most ``limit_bytes`` are read (cut at a character
    boundary), ``encoding`` is ``"utf-8"`` or ``"windows-1250"`` (usable as an HTTP charset) and
    ``truncated`` tells whether the file is longer. Never raises on undecodable bytes.
    """
    with open(path, "rb") as fh:
        data = fh.read(limit_bytes + 1)
    truncated = len(data) > limit_bytes
    data = data[:limit_bytes]
    if data.startswith(codecs.BOM_UTF8):
        data = data[len(codecs.BOM_UTF8):]
    decoder = codecs.getincrementaldecoder("utf-8")()
    try:
        # final=False keeps an incomplete multi-byte character at the cut out of the result.
        text = decoder.decode(data, final=not truncated)
        return text, "utf-8", truncated
    except UnicodeDecodeError:
        return data.decode("windows-1250", errors="replace"), "windows-1250", truncated
