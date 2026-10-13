import io

import pytest

from robeward import importer, pdf, storage, thumbs
from robeward.i18n import use_locale
from tests.pdfs import A0, A1, A4, LETTER, make_pdf


@pytest.mark.parametrize("name,expected", [
    ("pattern.pdf", "pattern.pdf"),
    ("../../etc/passwd", "passwd"),
    ("C:\\Users\\x\\dress.pdf", "dress.pdf"),
    ('a<b>c:d"e|f?g*h.pdf', "a_b_c_d_e_f_g_h.pdf"),
    ("CON.pdf", "_CON.pdf"),
    ("lpt1", "_lpt1"),
    ("name. . ", "name"),
    ("", "file"),
    ("   ", "file"),
    ("tab\there.pdf", "tab_here.pdf"),
])
def test_sanitize_filename(name, expected):
    assert storage.sanitize_filename(name) == expected


def test_sanitize_truncates_keeping_extension():
    out = storage.sanitize_filename("x" * 200 + ".pdf")
    assert len(out) == 80 and out.endswith(".pdf")


def test_stored_pdf_name_limit():
    name = storage.stored_pdf_name(12345, "Šaty " + "y" * 200 + ".PDF")
    assert name.startswith("12345-Šaty") and name.endswith(".pdf") and len(name) <= 80


def test_library_file_refuses_escape(config):
    with pytest.raises(storage.StorageError):
        storage.library_file(config, "../robeward.sqlite3")
    assert storage.library_file(config, "1/files/2-a.pdf").name == "2-a.pdf"


def test_atomic_write_and_hash(tmp_path):
    dest = tmp_path / "sub" / "out.bin"
    size, digest = storage.atomic_write_stream(io.BytesIO(b"hello"), dest)
    assert dest.read_bytes() == b"hello" and size == 5
    assert digest == storage.sha256_file(dest)
    assert list(dest.parent.iterdir()) == [dest]  # no temp files left


def test_stage_size_limit(config):
    config.max_upload_mb = 1
    with pytest.raises(storage.UploadTooLarge):
        storage.stage_stream(config, io.BytesIO(b"x" * (1024 * 1024 + 1)), "big.pdf")
    assert list(config.staging_path.iterdir()) == []


def test_staging_token_validation(config):
    for bad in ["../x", "short", "a/b" * 10, ""]:
        with pytest.raises(storage.StorageError):
            storage.staging_dir(config, bad)
    token, path, size, _ = storage.stage_stream(config, io.BytesIO(b"%PDF-1.4"), "a.pdf")
    assert storage.read_meta(config, token)["original_filename"] == "a.pdf"
    assert storage.staged_file(config, token) == path
    storage.discard_staged(config, token)
    with pytest.raises(storage.StorageError):
        storage.read_meta(config, token)


# --- pdf ---------------------------------------------------------------------------------

@pytest.mark.parametrize("size,name", [(A4, "A4"), (LETTER, "US Letter"), (A0, "A0"),
                                       (A1, "A1")])
def test_inspect_and_paper_names(tmp_path, size, name):
    for landscape in (False, True):
        info = pdf.inspect(make_pdf(tmp_path / "f.pdf", size, pages=3, landscape=landscape))
        assert info.page_count == 3
        assert pdf.paper_size_name(info.page_width_mm, info.page_height_mm) == name


def test_paper_size_tolerance_and_custom():
    assert pdf.paper_size_key(211.9, 295.1) == "A4"
    assert pdf.paper_size_key(212.5, 297) is None
    assert pdf.paper_size_name(600, 900.4) == "600 × 900 mm"
    with use_locale("en"):
        assert pdf.paper_size_name(None, None) == ""
    assert pdf.is_large_format(594, 841) and pdf.is_large_format(1189, 841)
    assert not pdf.is_large_format(420, 594)


def test_inspect_rejects_non_pdf(tmp_path):
    bad = tmp_path / "x.pdf"
    bad.write_bytes(b"hello, not a pdf")
    with pytest.raises(pdf.InvalidPdf):
        pdf.inspect(bad)
    broken = tmp_path / "y.pdf"
    broken.write_bytes(b"%PDF-1.4\ngarbage")
    with pytest.raises(pdf.InvalidPdf):
        pdf.inspect(broken)


def test_render_caps_pixels(tmp_path):
    path = make_pdf(tmp_path / "a0.pdf", A0)
    img = pdf.render_page(path, 0, 5000, max_pixels=1_000_000)
    assert img.width * img.height <= 1_000_000 * 1.01
    small = pdf.render_page(path, 0, 160)
    assert small.width == 160
    with pytest.raises(IndexError):
        pdf.render_page(path, 1, 160)
    assert pdf.render_page_webp(path, 0, 160)[:4] == b"RIFF"


def test_thumbnail_width_clamp():
    assert thumbs.clamp_width(1) == 160
    assert thumbs.clamp_width(161) == 320
    assert thumbs.clamp_width(99999) == max(thumbs.ALLOWED_WIDTHS)
    assert thumbs.clamp_width(None) == thumbs.DEFAULT_WIDTH


# --- heuristics --------------------------------------------------------------------------

@pytest.mark.parametrize("filename,size,role", [
    ("Dress_A0.pdf", A0, "copyshop"),
    ("Dress instructions.pdf", A0, "copyshop"),  # size wins
    ("Dress_Instructions.pdf", A4, "instructions"),
    ("Šaty - NÁVOD.pdf", A4, "instructions"),
    ("Hose_Anleitung.pdf", LETTER, "instructions"),
    ("dress-projector.pdf", A4, "projector"),
    ("dress_projector.pdf", (500, 700), "projector"),
    ("dress_a4.pdf", A4, "print"),
    ("dress.pdf", LETTER, "print"),
    ("dress.pdf", (500, 700), "other"),
])
def test_suggest_role(filename, size, role):
    assert importer.suggest_role(filename, *size) == role


@pytest.mark.parametrize("filename,name", [
    ("Ella_Dress_Instructions.pdf", "Ella Dress"),
    ("Ella-Dress-A0.pdf", "Ella Dress"),
    ("Kalhoty - návod.pdf", "Kalhoty"),
    ("Shirt_projector.pdf", "Shirt"),
    ("instructions.pdf", "instructions"),
    ("dir/sub/Coat.PDF", "Coat"),
])
def test_name_from_filename(filename, name):
    assert importer.name_from_filename(filename) == name
