import io
import zipfile

import pytest

from robeward import maintenance, staging, thumbs
from robeward.models import ConflictError, NotFound, ValidationError, patterns
from robeward.models import files as files_model
from tests import pdfs
from tests.helpers import create_pattern, sample_pattern, size_ids, stage, tag_ids


def library_files(config, pid):
    folder = config.library_dir / str(pid) / "files"
    return sorted(p.name for p in folder.iterdir()) if folder.exists() else []


def test_validate():
    assert patterns.PatternInput(name="  ").validate() == {"name": "Vyplňte název."}
    assert "name" in patterns.PatternInput(name="x" * 201).validate()
    assert patterns.PatternInput(name="Ella").validate() == {}
    data = patterns.PatternInput(name=" Ella  A ", notes="  \n", hardware=" zip\n",
                                 tag_ids={"garment_type": [1, 2], "general": [2, 3]})
    cleaned = data.cleaned()
    assert cleaned.name == "Ella A" and cleaned.notes is None and cleaned.hardware == " zip"
    assert cleaned.tag_ids == [1, 2, 3]


def test_create_and_detail(conn, config):
    pid = sample_pattern(conn, config)
    d = patterns.detail(conn, pid)
    assert d["pattern"]["name"] == "Ella" and not d["in_trash"]
    assert d["pattern"]["created_at"] == d["pattern"]["updated_at"]
    assert [t["name"] for t in d["tags"]["garment_type"]] == ["Šaty"]
    assert d["size_summary"] == "EU 36–40, S–M"
    kinds = [(f["kind"], f["display_name"]) for f in d["files"]]
    assert kinds == [("cover", "cover.jpg"), ("instructions", "Ella návod.pdf"),
                     ("pattern", "Ella A0.pdf"), ("other", "hotovo.png")]
    assert d["cover"]["kind"] == "cover"
    a0 = d["files"][2]
    assert a0["paper_size"] == "A0" and a0["is_pdf"] and a0["page_count"] == 1
    assert a0["stored_path"] == f"{pid}/files/{a0['id']}-Ella A0.pdf"
    assert files_model.file_abspath(config, a0).read_bytes()[:5] == b"%PDF-"
    # "Jen jako náhled": cover.jpg made the cover but isn't stored as a file.
    assert len(library_files(config, pid)) == 4
    by_name = patterns.detail(conn, pid, sort="name")["files"]
    assert [f["display_name"] for f in by_name] == ["cover.jpg", "Ella A0.pdf",
                                                   "Ella návod.pdf", "hotovo.png"]


def test_stored_name_uses_sniffed_extension(conn, config):
    pid = create_pattern(conn, config, files={"fotka.png": pdfs.jpeg_bytes(),
                                              "Poznámky:2026.markdown": pdfs.utf8_text()})
    names = [n.split("-", 1)[1] for n in library_files(config, pid)]
    assert sorted(names) == ["Poznámky_2026.md", "fotka.jpg"]


def test_create_validation_errors(conn, config):
    png = stage(config, conn, pdfs.png_bytes(), "a.png")
    txt = stage(config, conn, pdfs.utf8_text(), "a.txt")
    with pytest.raises(ValidationError) as info:
        patterns.create(conn, config, patterns.PatternInput(name=""),
                        [{"staged_id": png.id, "kind": "pattern"}], {"staged_id": txt.id})
    errors = info.value.errors
    assert errors["name"] == "Vyplňte název."
    assert errors[f"file:{png.id}"] == errors["files"]
    assert "jako Střih (povolené typy: PDF)" in errors["files"]
    assert "cover" in errors
    assert conn.execute("SELECT count(*) FROM patterns").fetchone()[0] == 0


def test_create_with_missing_upload(conn, config):
    with pytest.raises(staging.MissingUploads) as info:
        patterns.create(conn, config, patterns.PatternInput(name="x"),
                        [{"staged_id": "a" * 32}])
    assert info.value.staged_ids == ["a" * 32]


def test_create_rolls_back_files_on_failure(conn, config, monkeypatch):
    staged = stage(config, conn, pdfs.a4_pdf(), "a.pdf")

    def boom(*args, **kwargs):
        raise RuntimeError("index failed")

    monkeypatch.setattr(patterns.search, "index_pattern", boom)
    with pytest.raises(RuntimeError):
        patterns.create(conn, config, patterns.PatternInput(name="x"),
                        [{"staged_id": staged.id}])
    assert conn.execute("SELECT count(*) FROM patterns").fetchone()[0] == 0
    assert [p for p in config.library_dir.rglob("*") if p.is_file()] == []


def test_cover_optional(conn, config):
    broken = stage(config, conn, pdfs.png_bytes(), "a.png")
    broken.path.write_bytes(pdfs.truncated_png())  # breaks after the upload was inspected
    with pytest.raises(ValidationError) as info:
        patterns.create(conn, config, patterns.PatternInput(name="x"), [],
                        {"staged_id": broken.id})
    assert "Náhled se nepodařilo" in info.value.errors["cover"]
    pid = patterns.create(conn, config, patterns.PatternInput(name="x"), [],
                          {"staged_id": broken.id}, cover_optional=True)
    assert patterns.detail(conn, pid)["cover"] is None


def test_update_fields_tags_sizes(conn, config):
    pid = sample_pattern(conn, config)
    stamp = patterns.get(conn, pid)["updated_at"]
    data = patterns.input_for(conn, pid)
    data.name, data.is_made = "Ella 2", True
    data.tag_ids = tag_ids(conn, {"general": ["léto"]})
    data.size_ids = size_ids(conn, {"UK": ["10"]}) + [999999]  # unknown ids are ignored
    new_stamp = patterns.update(conn, config, pid, data, stamp)
    assert new_stamp > stamp
    d = patterns.detail(conn, pid)
    assert d["pattern"]["name"] == "Ella 2" and d["pattern"]["is_made"] == 1
    assert d["pattern"]["updated_at"] == new_stamp
    assert [t["name"] for t in d["tags"]["general"]] == ["léto"]
    assert d["tags"]["garment_type"] == []
    assert d["size_summary"] == "UK 10"


def test_update_conflict(conn, config):
    pid = create_pattern(conn, config)
    stamp = patterns.get(conn, pid)["updated_at"]
    data = patterns.input_for(conn, pid)
    patterns.update(conn, config, pid, data, stamp)  # e.g. saved on the tablet
    with pytest.raises(ConflictError) as info:
        patterns.update(conn, config, pid, data, stamp)
    assert info.value.current_updated_at == patterns.get(conn, pid)["updated_at"]
    with pytest.raises(NotFound):
        patterns.update(conn, config, 12345, data, stamp)


def test_quick_notes_conflict(conn, config):
    pid = create_pattern(conn, config)
    stamp = patterns.get(conn, pid)["updated_at"]
    new = patterns.set_notes(conn, pid, "prodloužit o 3 cm", stamp)
    assert patterns.get(conn, pid)["notes"] == "prodloužit o 3 cm"
    with pytest.raises(ConflictError):
        patterns.set_notes(conn, pid, "jiná poznámka", stamp)
    patterns.set_notes(conn, pid, "", new)
    assert patterns.get(conn, pid)["notes"] is None


def test_update_file_changes(conn, config):
    pid = sample_pattern(conn, config)
    files = {f["display_name"]: f for f in patterns.detail(conn, pid)["files"]}
    photo, navod, a0 = files["hotovo.png"], files["Ella návod.pdf"], files["Ella A0.pdf"]
    photo_path = files_model.file_abspath(config, photo)
    new_pdf = stage(config, conn, pdfs.letter_pdf(), "Ella Letter.pdf")
    stamp = patterns.get(conn, pid)["updated_at"]
    patterns.update(conn, config, pid, patterns.input_for(conn, pid), stamp, {
        "add": [{"staged_id": new_pdf.id, "kind": "pattern", "label": " US Letter "}],
        "edit": [{"file_id": a0["id"], "label": "Copy shop"},
                 {"file_id": navod["id"], "kind": "other"}],
        "remove": [photo["id"]],
    })
    after = {f["display_name"]: f for f in patterns.detail(conn, pid)["files"]}
    assert set(after) == {"cover.jpg", "Ella návod.pdf", "Copy shop", "US Letter"}
    assert after["Ella návod.pdf"]["kind"] == "other"
    assert after["US Letter"]["paper_size"] == "US Letter"
    assert not photo_path.exists()


def test_update_file_change_errors(conn, config):
    pid = sample_pattern(conn, config)
    other = sample_pattern(conn, config, "Kalle")
    files = {f["display_name"]: f for f in patterns.detail(conn, pid)["files"]}
    foreign = patterns.detail(conn, other)["files"][1]
    stamp = patterns.get(conn, pid)["updated_at"]
    with pytest.raises(ValidationError) as info:
        patterns.update(conn, config, pid, patterns.input_for(conn, pid), stamp, {
            "edit": [{"file_id": files["hotovo.png"]["id"], "kind": "pattern"}],
            "remove": [foreign["id"], files["cover.jpg"]["id"]],
        })
    errors = info.value.errors
    assert "Střih" in errors[f"file:{files['hotovo.png']['id']}"]
    assert f"file:{foreign['id']}" in errors and f"file:{files['cover.jpg']['id']}" in errors
    assert patterns.get(conn, pid)["updated_at"] == stamp


def test_replace_file(conn, config):
    pid = sample_pattern(conn, config)
    files = {f["display_name"]: f for f in patterns.detail(conn, pid)["files"]}
    navod = files["Ella návod.pdf"]
    old_path = files_model.file_abspath(config, navod)
    conn.execute("UPDATE pattern_files SET label = 'Návod CZ' WHERE id = ?", (navod["id"],))
    thumb = thumbs.thumbnail_path(config, navod, 1, 160)
    assert thumb.exists()
    # Replace a PDF with a Markdown file: same id/kind/label, new extension.
    md = stage(config, conn, pdfs.utf8_text(), "navod-v2.md")
    stamp = patterns.get(conn, pid)["updated_at"]
    patterns.update(conn, config, pid, patterns.input_for(conn, pid), stamp,
                    {"replace": [{"file_id": navod["id"], "staged_id": md.id}]})
    row = files_model.get_file(conn, navod["id"])
    assert (row["kind"], row["label"], row["original_filename"]) == (
        "instructions", "Návod CZ", "navod-v2.md")
    assert row["stored_path"] == navod["stored_path"].removesuffix(".pdf") + ".md"
    assert row["page_count"] is None and row["sha256"] == md.sha256
    assert not old_path.exists() and not thumb.exists()
    assert files_model.file_abspath(config, row).read_bytes() == pdfs.utf8_text()
    # A pattern file only accepts PDFs.
    png = stage(config, conn, pdfs.png_bytes(), "x.png")
    with pytest.raises(ValidationError):
        patterns.update(conn, config, pid, patterns.input_for(conn, pid), None,
                        {"replace": [{"file_id": files["Ella A0.pdf"]["id"],
                                      "staged_id": png.id}]})


def test_replace_content_same_extension(conn, config, tmp_path):
    pid = create_pattern(conn, config, files={"a.pdf": pdfs.a4_pdf()})
    row = patterns.detail(conn, pid)["files"][0]
    stamp = patterns.get(conn, pid)["updated_at"]
    src = pdfs.write(tmp_path / "stitched.pdf", pdfs.a0_pdf())
    updated = files_model.replace_content(conn, config, row["id"], src, "a-sesito.pdf")
    assert updated["stored_path"] == row["stored_path"]
    assert updated["page_width_mm"] == pytest.approx(841, abs=0.5)
    assert files_model.file_abspath(config, updated).read_bytes() == src.read_bytes()
    assert patterns.get(conn, pid)["updated_at"] > stamp
    assert [n for n in library_files(config, pid) if n.startswith(".")] == []
    bad = pdfs.write(tmp_path / "x.png", pdfs.png_bytes())
    with pytest.raises(staging.RejectedFile):
        files_model.replace_content(conn, config, row["id"], bad, "x.png")
    patterns.trash(conn, pid)
    with pytest.raises(NotFound):
        files_model.replace_content(conn, config, row["id"], src, "a.pdf")


def test_add_file(conn, config, tmp_path):
    pid = create_pattern(conn, config)
    src = pdfs.write(tmp_path / "s.pdf", pdfs.a0_pdf())
    file_id = files_model.add_file(conn, config, pid, src, "Ella-sesito.pdf", "pattern",
                                   files_model.STITCHED_LABEL)
    row = files_model.get_file(conn, file_id)
    assert row["label"] == "Sešito" and row["kind"] == "pattern"


def test_toggle_favorite_and_bulk(conn, config):
    a, b, c = (create_pattern(conn, config, name) for name in ("A", "B", "C"))
    assert patterns.toggle_favorite(conn, a) is True
    assert patterns.toggle_favorite(conn, a) is False
    dress = tag_ids(conn, {"garment_type": ["Šaty"]})
    patterns.bulk_apply(conn, [a], "add_tags", dress)
    before = {p: patterns.get(conn, p)["updated_at"] for p in (a, b, c)}
    assert patterns.bulk_apply(conn, [a, b, c], "add_tags", dress) == [b, c]
    assert patterns.get(conn, a)["updated_at"] == before[a]
    assert patterns.get(conn, b)["updated_at"] > before[b]
    assert patterns.bulk_apply(conn, [a, b], "remove_tags", dress) == [a, b]
    assert patterns.bulk_apply(conn, [a, b], "made") == [a, b]
    assert patterns.bulk_apply(conn, [a, b, c], "made") == [c]
    assert patterns.bulk_apply(conn, [a], "favorite") == [a]
    assert patterns.bulk_apply(conn, [a, b, c, 999], "trash") == [a, b, c]
    assert patterns.bulk_apply(conn, [a], "not_made") == []  # trashed patterns are skipped
    assert patterns.restore_many(conn, [a, b, c]) == [a, b, c]
    with pytest.raises(ValueError):
        patterns.bulk_apply(conn, [a], "explode")
    with pytest.raises(ValueError):
        patterns.bulk_apply(conn, [a], "add_tags", [])


def test_trash_restore_purge(conn, config):
    pid = sample_pattern(conn, config)
    file_ids = [f["id"] for f in patterns.detail(conn, pid)["files"]]
    for row in patterns.detail(conn, pid)["files"]:
        thumbs.thumbnail_path(config, row, 1, 160)
    assert not patterns.purge(conn, config, pid)  # only from the trash
    assert patterns.trash(conn, pid) and not patterns.trash(conn, pid)
    assert patterns.get(conn, pid) is None
    assert patterns.detail(conn, pid, include_deleted=True)["in_trash"]
    assert (config.library_dir / str(pid)).exists()
    assert patterns.restore(conn, pid) and not patterns.restore(conn, pid)
    patterns.trash(conn, pid)
    assert patterns.purge(conn, config, pid)
    assert not (config.library_dir / str(pid)).exists()
    assert all(not thumbs.thumbs_dir(config, f).exists() for f in file_ids)
    assert conn.execute("SELECT count(*) FROM pattern_files").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM patterns_fts WHERE patterns_fts MATCH 'ella'"
                        ).fetchone()[0] == 0


def test_empty_trash_and_expiry(conn, config):
    old, new, active = (create_pattern(conn, config, n) for n in ("Old", "New", "Active"))
    patterns.trash(conn, old)
    patterns.trash(conn, new)
    conn.execute("UPDATE patterns SET deleted_at = '2020-01-01T00:00:00+00:00' WHERE id = ?",
                 (old,))
    assert patterns.purge_expired(conn, config, 0) == 0
    assert patterns.purge_expired(conn, config, 30) == 1
    assert patterns.get(conn, old, include_deleted=True) is None
    assert patterns.empty_trash(conn, config) == 1
    assert patterns.get(conn, active) is not None


def test_startup_purges_expired(config, conn):
    pid = create_pattern(conn, config)
    conn.execute("UPDATE patterns SET deleted_at = '2020-01-01T00:00:00+00:00' WHERE id = ?",
                 (pid,))
    maintenance.startup(config)
    assert patterns.get(conn, pid, include_deleted=True) is not None
    config.trash_retention_days = 30
    maintenance.startup(config)
    assert patterns.get(conn, pid, include_deleted=True) is None


def test_updated_at_strictly_increases(conn, config):
    pid = create_pattern(conn, config)
    stamps = [patterns.get(conn, pid)["updated_at"]]
    for _ in range(3):
        stamps.append(patterns.set_notes(conn, pid, "x", stamps[-1]))
    assert stamps == sorted(set(stamps))


def test_zip_download(conn, config):
    pid = create_pattern(conn, config, "Ella: šaty", files={
        "návod.pdf": pdfs.a4_pdf(), "foto.png": pdfs.png_bytes(), "x.txt": pdfs.utf8_text()},
        cover="foto.png")
    dup = stage(config, conn, pdfs.letter_pdf(), "NÁVOD.pdf")
    patterns.update(conn, config, pid, patterns.input_for(conn, pid), None,
                    {"add": [{"staged_id": dup.id, "kind": "other"}]})
    chunks = list(files_model.iter_zip(conn, config, pid))
    data = b"".join(chunks)
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        assert zf.testzip() is None
        names = zf.namelist()
        assert sorted(names) == ["NÁVOD (2).pdf", "foto.png", "náhled.webp", "návod.pdf",
                                 "x.txt"]
        assert all(i.compress_type == zipfile.ZIP_STORED for i in zf.infolist())
        assert all(i.flag_bits & 0x800 for i in zf.infolist() if not i.filename.isascii())
        assert zf.read("x.txt") == pdfs.utf8_text()
        assert zf.read("náhled.webp")[8:12] == b"WEBP"
    assert files_model.zip_filename("Ella: šaty") == "Ella_ šaty.zip"
