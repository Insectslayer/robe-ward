import threading

import pytest

from robeward import filetypes, pdf
from robeward.filetypes import FileType, RejectedFile
from tests import pdfs


@pytest.mark.parametrize(
    ("data", "name", "expected"),
    [
        (pdfs.a4_pdf(), "x.bin", FileType.PDF),
        (pdfs.jpeg_bytes(), "x.png", FileType.JPEG),
        (pdfs.png_bytes(), "x", FileType.PNG),
        (pdfs.webp_bytes(), "x.jpg", FileType.WEBP),
        (pdfs.utf8_text(), "navod.txt", FileType.TXT),
        (pdfs.cp1250_text(), "Poznámky.MD", FileType.MD),
        (pdfs.zip_bytes({"a.txt": b"a"}), "a.pdf", FileType.ZIP),
        (pdfs.tar_bytes({"a.txt": b"a"}), "a", FileType.TAR),
        (pdfs.tar_bytes({"a.txt": b"a"}, mode="w:gz"), "a.tgz", FileType.TAR),
        (pdfs.tar_bytes({"a.txt": b"a"}, mode="w:bz2"), "a.tar.bz2", FileType.TAR),
        (pdfs.tar_bytes({"a.txt": b"a"}, mode="w:xz"), "a.tar.xz", FileType.TAR),
        (pdfs.utf8_text(), "readme.doc", None),
        (b"\x00\x01\x02 binary", "x.exe", None),
        (b"", "empty.pdf", None),
    ],
)
def test_sniff(tmp_path, data, name, expected):
    path = pdfs.write(tmp_path / "upload", data)
    assert filetypes.sniff(path, name) == expected


@pytest.mark.parametrize(
    ("data", "name", "message"),
    [
        (pdfs.broken_pdf(), "x.pdf", pdf.MSG_BAD_PDF),
        (pdfs.truncated_png(), "x.png", filetypes.MSG_BAD_IMAGE),
        (b"text with \x00 NUL", "x.txt", filetypes.MSG_BINARY_TEXT),
        (b"\x81\x83\x88 undefined in cp1250", "x.txt", filetypes.MSG_BAD_TEXT_ENCODING),
    ],
)
def test_sniff_rejects(tmp_path, data, name, message):
    path = pdfs.write(tmp_path / "upload", data)
    with pytest.raises(RejectedFile) as info:
        filetypes.sniff(path, name)
    assert info.value.message == message


def test_text_encodings(tmp_path):
    utf = pdfs.write(tmp_path / "u.txt", pdfs.utf8_text())
    win = pdfs.write(tmp_path / "w.txt", pdfs.cp1250_text())
    assert filetypes.detect_text_encoding(utf) == "utf-8"
    assert filetypes.detect_text_encoding(win) == "windows-1250"
    assert filetypes.read_text(utf) == (pdfs.CZECH_TEXT, "utf-8", False)
    assert filetypes.read_text(win) == (pdfs.CZECH_TEXT, "windows-1250", False)


def test_read_text_truncates_at_char_boundary(tmp_path):
    path = pdfs.write(tmp_path / "u.txt", ("ž" * 10).encode())  # 2 bytes per char
    text, encoding, truncated = filetypes.read_text(path, limit_bytes=5)
    assert (text, encoding, truncated) == ("žž", "utf-8", True)
    bom = pdfs.write(tmp_path / "b.txt", b"\xef\xbb\xbfahoj")
    assert filetypes.read_text(bom)[0] == "ahoj"


def test_kinds_and_paths():
    assert filetypes.accepted_for_kind("pattern", FileType.PDF)
    assert not filetypes.accepted_for_kind("pattern", FileType.PNG)
    assert filetypes.accepted_for_kind("instructions", FileType.MD)
    assert not filetypes.accepted_for_kind("cover", FileType.WEBP)
    assert filetypes.type_for_path("3/files/7-Ella.JPG") == FileType.JPEG
    assert filetypes.type_for_path("3/files/7-cover.webp") == FileType.WEBP
    assert filetypes.type_for_path("x.zip") is None
    assert filetypes.accepted_labels("pattern") == "PDF"
    assert filetypes.is_hidden_path("__MACOSX/a.pdf")
    assert filetypes.is_hidden_path("a/._a.pdf")
    assert filetypes.is_hidden_path("Thumbs.db")
    assert not filetypes.is_hidden_path("a/b.pdf")


def test_pdf_inspect(tmp_path):
    a4 = pdfs.write(tmp_path / "a4.pdf", pdfs.a4_pdf(pages=3))
    info = pdf.inspect(a4)
    assert info.page_count == 3
    assert info.page_width_mm == pytest.approx(210, abs=0.1)
    assert info.page_height_mm == pytest.approx(297, abs=0.1)
    letter = pdf.inspect(pdfs.write(tmp_path / "l.pdf", pdfs.letter_pdf()))
    assert pdf.paper_size_name(letter.page_width_mm, letter.page_height_mm) == "US Letter"
    with pytest.raises(RejectedFile):
        pdf.inspect(pdfs.write(tmp_path / "bad.pdf", pdfs.broken_pdf()))


@pytest.mark.parametrize(
    ("w", "h", "name"),
    [
        (841, 1189, "A0"),
        (1189, 841, "A0"),
        (594, 841, "A1"),
        (420, 594, "A2"),
        (297, 420, "A3"),
        (211.5, 296, "A4"),
        (297, 210, "A4"),
        (215.9, 279.4, "US Letter"),
        (213, 297, "213 × 297 mm"),
        (914.4, 1500, "914 × 1 500 mm"),
    ],
)
def test_paper_size_name(w, h, name):
    assert pdf.paper_size_name(w, h) == name


def test_larger_than_a3():
    assert not pdf.is_larger_than_a3(297, 420)
    assert not pdf.is_larger_than_a3(421, 298)
    assert pdf.is_larger_than_a3(420, 594)
    assert pdf.is_larger_than_a3(215, 500)


def test_render_page_caps_pixels(tmp_path):
    a0 = pdfs.write(tmp_path / "a0.pdf", pdfs.a0_pdf(pages=2))
    image = pdf.render_page(a0, 1, 4000, max_pixels=1_000_000)
    assert image.width * image.height <= 1_000_000
    assert image.mode == "RGB"
    small = pdf.render_page(a0, 0, 160)
    assert small.width == 160
    with pytest.raises(IndexError):
        pdf.render_page(a0, 2, 160)


def test_pdf_calls_are_thread_safe(tmp_path):
    path = pdfs.write(tmp_path / "a4.pdf", pdfs.a4_pdf(pages=2))
    errors = []

    def work():
        try:
            for _ in range(5):
                pdf.inspect(path)
                pdf.render_page(path, 1, 100)
        except Exception as exc:  # pragma: no cover - only on failure
            errors.append(exc)

    threads = [threading.Thread(target=work) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
