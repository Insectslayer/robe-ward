import io
import sqlite3

import pytest
from PIL import Image

from robeward import covers, thumbs
from robeward.models import files as files_model
from robeward.models import patterns
from tests import pdfs
from tests.helpers import create_pattern, stage


def webp_size(data: bytes) -> tuple[int, int]:
    with Image.open(io.BytesIO(data)) as im:
        assert im.format == "WEBP"
        return im.size


def test_make_cover_from_image(tmp_path):
    path = pdfs.write(tmp_path / "big.jpg", pdfs.jpeg_bytes((2400, 1800)))
    assert webp_size(covers.make_cover(path, "jpeg")) == (1200, 900)
    small = pdfs.write(tmp_path / "small.png", pdfs.png_bytes((300, 200)))
    assert webp_size(covers.make_cover(small, "png")) == (300, 200)


def test_make_cover_from_pdf(tmp_path):
    path = pdfs.write(tmp_path / "a0.pdf", pdfs.a0_pdf(pages=2))
    width, height = webp_size(covers.make_cover(path, "pdf"))
    assert max(width, height) <= 1200 and height > width


def test_make_cover_errors(tmp_path):
    with pytest.raises(covers.CoverError) as info:
        covers.make_cover(pdfs.write(tmp_path / "x.txt", b"text"), "txt", "x.txt")
    assert info.value.message == "Náhled se nepodařilo vytvořit ze souboru „x.txt“."
    with pytest.raises(covers.CoverError):
        covers.make_cover(pdfs.write(tmp_path / "x.png", pdfs.truncated_png()), "png")


def test_set_cover_replaces_old_one(conn, config, tmp_path):
    pid = create_pattern(conn, config)
    src = pdfs.write(tmp_path / "foto.png", pdfs.png_bytes((100, 80)))
    first = covers.set_cover(conn, config, pid, src, "png", "foto.png")
    row = files_model.get_file(conn, first)
    assert row["kind"] == "cover" and row["original_filename"] == "foto.png"
    assert row["stored_path"] == f"{pid}/files/{first}-cover.webp"
    first_path = files_model.file_abspath(config, row)
    assert first_path.is_file() and len(row["sha256"]) == 64
    assert thumbs.thumbnail_path(config, row, 1, 160).is_file()
    pdf_src = pdfs.write(tmp_path / "n.pdf", pdfs.a4_pdf())
    second = covers.set_cover(conn, config, pid, pdf_src, "pdf", "n.pdf")
    assert not first_path.exists()
    assert not thumbs.thumbs_dir(config, first).exists()
    assert covers.get_cover(conn, pid)["id"] == second
    assert conn.execute("SELECT count(*) FROM pattern_files WHERE pattern_id = ? AND "
                        "kind = 'cover'", (pid,)).fetchone()[0] == 1
    assert covers.remove_cover(conn, config, pid)
    assert covers.get_cover(conn, pid) is None
    assert not covers.remove_cover(conn, config, pid)


def test_one_cover_rule_rolls_back_files(conn, config, tmp_path):
    pid = create_pattern(conn, config)
    src = pdfs.write(tmp_path / "a.png", pdfs.png_bytes())
    covers.set_cover(conn, config, pid, src, "png", "a.png")
    before = sorted(p.name for p in (config.library_dir / str(pid) / "files").iterdir())
    data = covers.make_cover(src, "png")
    # A raw second cover row breaks the unique index; the journal removes the written file.
    with pytest.raises(sqlite3.IntegrityError), files_model.file_transaction(conn) as journal:
        journal.put_bytes(data, config.library_dir / str(pid) / "files" / "999-cover.webp")
        conn.execute("INSERT INTO pattern_files (pattern_id, kind, stored_path, added_at) "
                     "VALUES (?, 'cover', 'x', 'now')", (pid,))
    after = sorted(p.name for p in (config.library_dir / str(pid) / "files").iterdir())
    assert after == before


def test_thumbnails(conn, config):
    pid = create_pattern(conn, config, files={
        "n.pdf": pdfs.a4_pdf(pages=2), "f.jpg": pdfs.jpeg_bytes((800, 600)),
        "t.txt": pdfs.utf8_text()})
    rows = {f["original_filename"]: f for f in files_model.list_files(conn, pid)}
    path = thumbs.thumbnail_path(config, rows["n.pdf"], 2, 300)
    assert path.name == "p2-320.webp" and path.parent.name == str(rows["n.pdf"]["id"])
    with Image.open(path) as im:
        assert im.width == 320
    assert thumbs.thumbnail_path(config, rows["n.pdf"], 3, 160) is None
    assert thumbs.thumbnail_path(config, rows["n.pdf"], 0, 160) is None
    img = thumbs.thumbnail_path(config, rows["f.jpg"], 1, 5000)
    assert img.name == "p1-1200.webp"
    with Image.open(img) as im:
        assert im.size == (800, 600)  # never upscaled
    assert thumbs.thumbnail_path(config, rows["f.jpg"], 2, 160) is None
    assert thumbs.thumbnail_path(config, rows["t.txt"], 1, 160) is None
    assert thumbs.cache_size(config) > 0
    thumbs.delete_for_file(config, rows["n.pdf"]["id"])
    assert not path.exists()


@pytest.mark.parametrize(("asked", "width"), [(None, 320), (1, 160), (160, 160), (161, 320),
                                              (640, 640), (9999, 1200), (-5, 320)])
def test_clamp_width(asked, width):
    assert thumbs.clamp_width(asked) == width


def test_cover_from_staged_and_existing_file(conn, config):
    staged = stage(config, conn, pdfs.webp_bytes((500, 500)), "cover.webp")
    pid = create_pattern(conn, config, files={"navod.pdf": pdfs.a4_pdf()})
    stamp = patterns.get(conn, pid)["updated_at"]
    stamp = patterns.update(conn, config, pid, patterns.input_for(conn, pid), stamp,
                            cover_change={"staged_id": staged.id})
    cover = covers.get_cover(conn, pid)
    assert cover["original_filename"] == "cover.webp"
    navod = next(f for f in files_model.list_files(conn, pid) if f["kind"] != "cover")
    patterns.update(conn, config, pid, patterns.input_for(conn, pid), stamp,
                    cover_change={"file_id": navod["id"]})
    cover = covers.get_cover(conn, pid)
    assert cover["original_filename"] == "navod.pdf"
    # The source file itself is untouched and still a normal file.
    assert files_model.get_file(conn, navod["id"])["kind"] == "instructions"
