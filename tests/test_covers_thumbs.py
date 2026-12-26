import pytest
from PIL import Image

from robeward import thumbs
from robeward.models import ValidationError, patterns
from robeward.models import files as files_model
from tests import pdfs
from tests.helpers import create_pattern, stage


def cover_name(conn, pid):
    cover = files_model.get_cover(conn, pid)
    return cover["original_filename"] if cover else None


def save(conn, config, pid, **kwargs):
    stamp = patterns.get(conn, pid)["updated_at"]
    return patterns.update(conn, config, pid, patterns.input_for(conn, pid), stamp, **kwargs)


def files_of(conn, pid):
    return {f["original_filename"]: f for f in files_model.list_files(conn, pid)}


def test_cover_is_one_of_the_files(conn, config):
    pid = create_pattern(conn, config, files={"navod.pdf": pdfs.a4_pdf(),
                                              "foto.png": pdfs.png_bytes()}, cover="foto.png")
    files = files_of(conn, pid)
    assert set(files) == {"navod.pdf", "foto.png"}
    assert files["foto.png"]["is_cover"] == 1 and files["foto.png"]["kind"] == "other"
    assert patterns.detail(conn, pid)["cover"]["id"] == files["foto.png"]["id"]
    # Another file, a new one, and none.
    save(conn, config, pid, cover_change={"file_id": files["navod.pdf"]["id"]})
    assert cover_name(conn, pid) == "navod.pdf"
    new = stage(config, conn, pdfs.webp_bytes((500, 500)), "nový.webp")
    save(conn, config, pid, file_changes={"add": [{"staged_id": new.id}]},
         cover_change={"staged_id": new.id})
    assert cover_name(conn, pid) == "nový.webp"
    save(conn, config, pid, cover_change="keep")
    assert cover_name(conn, pid) == "nový.webp"
    save(conn, config, pid, cover_change="remove")
    assert cover_name(conn, pid) is None and len(files_of(conn, pid)) == 3


def test_cover_must_be_a_pdf_or_image_of_the_pattern(conn, config):
    pid = create_pattern(conn, config, files={"t.txt": pdfs.utf8_text(), "a.pdf": pdfs.a4_pdf()})
    other = create_pattern(conn, config, "Jiný", files={"b.pdf": pdfs.a4_pdf(pages=2)})
    files = files_of(conn, pid)
    loose = stage(config, conn, pdfs.png_bytes(), "jen nahraný.png")
    for change, kwargs in [
        ({"file_id": files["t.txt"]["id"]}, {}),
        ({"file_id": files_of(conn, other)["b.pdf"]["id"]}, {}),
        ({"staged_id": loose.id}, {}),  # uploaded, but not among the files
        ({"file_id": files["a.pdf"]["id"]},
         {"file_changes": {"remove": [files["a.pdf"]["id"]]}}),
    ]:
        with pytest.raises(ValidationError) as info:
            save(conn, config, pid, cover_change=change, **kwargs)
        assert "Náhledem může být jen" in info.value.errors["cover"]
    assert cover_name(conn, pid) is None


def test_cover_follows_its_file(conn, config):
    pid = create_pattern(conn, config, files={"a.pdf": pdfs.a4_pdf()}, cover="a.pdf")
    row = files_model.get_cover(conn, pid)
    save(conn, config, pid, file_changes={"edit": [{"file_id": row["id"],
                                                    "kind": "instructions"}]})
    image = stage(config, conn, pdfs.png_bytes(), "b.png")
    save(conn, config, pid, file_changes={"replace": [{"file_id": row["id"],
                                                       "staged_id": image.id}]})
    assert cover_name(conn, pid) == "b.png"  # the new content is the cover
    text = stage(config, conn, pdfs.utf8_text(), "c.txt")
    save(conn, config, pid, file_changes={"replace": [{"file_id": row["id"],
                                                       "staged_id": text.id}]})
    assert cover_name(conn, pid) is None  # a text can't be
    save(conn, config, pid, file_changes={"add": [{"staged_id": image.id}]},
         cover_change={"staged_id": image.id})
    save(conn, config, pid,
         file_changes={"remove": [files_model.get_cover(conn, pid)["id"]]})
    assert cover_name(conn, pid) is None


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
