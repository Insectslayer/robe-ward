"""Fixture file generators for tests: PDFs, images, text files and archives.

Everything is generated on the fly; no binary fixtures are committed. Functions named ``*_bytes``
return the content; ``write(path, data)`` puts it on disk.
"""

import io
import stat
import tarfile
import time
import zipfile
from pathlib import Path

import pypdfium2 as pdfium
from PIL import Image

PT_PER_MM = 72 / 25.4

# Page sizes in points (width, height), portrait.
A0 = (841 * PT_PER_MM, 1189 * PT_PER_MM)
A3 = (297 * PT_PER_MM, 420 * PT_PER_MM)
A4 = (210 * PT_PER_MM, 297 * PT_PER_MM)
LETTER = (612.0, 792.0)


def write(path: str | Path, data: bytes) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


# --- PDFs ---------------------------------------------------------------------------------------


def pdf_bytes(page_size: tuple[float, float] = A4, pages: int = 1,
              sizes: list[tuple[float, float]] | None = None) -> bytes:
    """A PDF with ``pages`` blank pages of ``page_size`` (or one page per entry of ``sizes``)."""
    doc = pdfium.PdfDocument.new()
    for width, height in sizes or [page_size] * pages:
        doc.new_page(width, height)
    buf = io.BytesIO()
    doc.save(buf)
    doc.close()
    return buf.getvalue()


def a4_pdf(pages: int = 1) -> bytes:
    return pdf_bytes(A4, pages)


def letter_pdf(pages: int = 1) -> bytes:
    return pdf_bytes(LETTER, pages)


def a0_pdf(pages: int = 1) -> bytes:
    return pdf_bytes(A0, pages)


def broken_pdf() -> bytes:
    return b"%PDF-1.7\n1 0 obj << /Type /Catalog >> garbage without xref\n"


# --- images -------------------------------------------------------------------------------------


def image_bytes(fmt: str = "PNG", size: tuple[int, int] = (64, 48),
                color: tuple[int, int, int] = (200, 40, 90)) -> bytes:
    """An image in ``fmt`` ("JPEG", "PNG" or "WEBP")."""
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, fmt)
    return buf.getvalue()


def jpeg_bytes(size: tuple[int, int] = (64, 48)) -> bytes:
    return image_bytes("JPEG", size)


def png_bytes(size: tuple[int, int] = (64, 48)) -> bytes:
    return image_bytes("PNG", size)


def webp_bytes(size: tuple[int, int] = (64, 48)) -> bytes:
    return image_bytes("WEBP", size)


def truncated_png() -> bytes:
    data = png_bytes((300, 300))
    return data[: len(data) // 2]


# --- text ---------------------------------------------------------------------------------------

CZECH_TEXT = "Příliš žluťoučký kůň úpěl ďábelské ódy.\nŠaty: 2,4 m látky.\n"


def utf8_text(text: str = CZECH_TEXT) -> bytes:
    return text.encode("utf-8")


def cp1250_text(text: str = CZECH_TEXT) -> bytes:
    return text.encode("windows-1250")


# --- archives -----------------------------------------------------------------------------------


def _legacy_zipinfo(encoding: str) -> type[zipfile.ZipInfo]:
    """A ZipInfo class writing names in ``encoding`` without the UTF-8 flag."""

    class LegacyZipInfo(zipfile.ZipInfo):
        def _encodeFilenameFlags(self):  # noqa: N802 (zipfile's name)
            return self.filename.encode(encoding), self.flag_bits & ~0x800

    return LegacyZipInfo


def zip_bytes(entries: dict[str, bytes], *, name_encoding: str | None = None,
              compression: int = zipfile.ZIP_DEFLATED, symlinks: dict[str, str] | None = None,
              encrypted_flag: bool = False) -> bytes:
    """A ZIP with ``entries`` (name → content; names ending in "/" are directories).

    ``name_encoding`` (e.g. "cp852" as old Czech Windows did) writes names without the UTF-8
    flag; ``symlinks`` adds symlink entries (name → target);
    ``encrypted_flag`` marks the entries as encrypted (content isn't really encrypted).
    """
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression) as zf:
        for name, data in entries.items():
            cls = _legacy_zipinfo(name_encoding) if name_encoding else zipfile.ZipInfo
            info = cls(name, time.localtime()[:6])
            info.compress_type = compression
            if name.endswith("/"):
                info.external_attr = (stat.S_IFDIR | 0o755) << 16 | 0x10
            else:
                info.external_attr = (stat.S_IFREG | 0o644) << 16
            zf.writestr(info, data)
            if encrypted_flag:  # zipfile resets the flags while writing; mark the central dir
                zf.filelist[-1].flag_bits |= 0x1
        for name, target in (symlinks or {}).items():
            info = zipfile.ZipInfo(name, time.localtime()[:6])
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            zf.writestr(info, target)
    return buf.getvalue()


def tar_bytes(entries: dict[str, bytes], *, mode: str = "w", symlinks: dict[str, str] | None = None,
              hardlinks: dict[str, str] | None = None, devices: list[str] | None = None) -> bytes:
    """A TAR (``mode`` "w", "w:gz", "w:bz2" or "w:xz") with regular files and special entries."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode=mode) as tf:
        for name, data in entries.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mtime = int(time.time())
            tf.addfile(info, io.BytesIO(data))
        for kind, items in ((tarfile.SYMTYPE, symlinks), (tarfile.LNKTYPE, hardlinks)):
            for name, target in (items or {}).items():
                info = tarfile.TarInfo(name)
                info.type = kind
                info.linkname = target
                tf.addfile(info)
        for name in devices or []:
            info = tarfile.TarInfo(name)
            info.type = tarfile.CHRTYPE
            tf.addfile(info)
    return buf.getvalue()


def nested_zip(depth: int, leaf: dict[str, bytes] | None = None) -> bytes:
    """``depth`` levels of ZIPs: level-1.zip contains level-2.zip … the innermost holds ``leaf``."""
    data = zip_bytes(leaf or {"navod.pdf": a4_pdf()})
    for level in range(depth, 1, -1):
        data = zip_bytes({f"level-{level}.zip": data, f"file-{level}.txt": utf8_text()})
    return data


def zip_bomb(unpacked_bytes: int) -> bytes:
    """A small ZIP that expands to ``unpacked_bytes`` of zeros."""
    return zip_bytes({"bomb.txt": b"\x00" * unpacked_bytes})
