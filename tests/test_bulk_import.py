"""Committing bulk-import rows (SPEC §6.5) and loading uploads into the tree."""

import shutil

from robeward import bulk_import, covers, importer, staging
from robeward.models import patterns
from tests import pdfs
from tests.helpers import create_pattern, stage


def spec(name, files, cover=None, tags=None):
    return {"key": name, "name": name, "tags": tags or {},
            "files": [{"staged_id": f.id, "kind": kind} for f, kind in files],
            "cover": {"staged_id": cover.id} if cover else None}


def test_commit_creates_the_pattern_and_is_idempotent(config, conn):
    navod = stage(config, conn, pdfs.a4_pdf(), "navod.pdf")
    strih = stage(config, conn, pdfs.a0_pdf(), "A0.pdf")
    cover = stage(config, conn, pdfs.jpeg_bytes(), "cover.jpg")
    row = spec("Ella", [(navod, "instructions"), (strih, "pattern")], cover,
               tags={"garment_type": ["dress", "Top"], "audience": ["ženy"],
                     "general": ["nový štítek", "Nový štítek"]})
    result = bulk_import.commit_row(conn, config, row)
    assert result.status == bulk_import.IMPORTED and result.warning is None
    detail = patterns.detail(conn, result.pattern_id)
    assert detail["pattern"]["name"] == "Ella"
    kinds = sorted((f["kind"], f["original_filename"]) for f in detail["files"])
    assert kinds == [("cover", "cover.jpg"), ("instructions", "navod.pdf"),
                     ("pattern", "A0.pdf")]  # cover.jpg itself isn't stored ("jen náhled")
    tags = {k: [t["name"] for t in v] for k, v in detail["tags"].items() if v}
    assert tags == {"garment_type": ["Šaty", "Top"], "audience": ["Ženy"],
                    "general": ["nový štítek"]}
    for staged in (navod, strih, cover):
        assert staging.imported_pattern(config, staged.id) == result.pattern_id
    again = bulk_import.commit_row(conn, config, row)
    assert again.status == bulk_import.ALREADY_IMPORTED and again.ok
    assert again.pattern_id == result.pattern_id
    assert "Ella" in again.message
    assert conn.execute("SELECT count(*) FROM patterns").fetchone()[0] == 1


def test_commit_validation_errors(config, conn):
    staged = stage(config, conn, pdfs.a4_pdf(), "a.pdf")
    result = bulk_import.commit_row(conn, config, spec("  ", [(staged, "pattern")]))
    assert result.status == bulk_import.INVALID and "name" in result.errors
    result = bulk_import.commit_row(conn, config, spec("Ella", []))
    assert result.status == bulk_import.INVALID
    assert result.errors["files"] == bulk_import.MSG_NO_FILES
    png = stage(config, conn, pdfs.png_bytes(), "b.png")
    result = bulk_import.commit_row(conn, config, spec("Ella", [(png, "pattern")]))
    assert result.status == bulk_import.INVALID and f"file:{png.id}" in result.errors
    assert result.error_text()
    assert conn.execute("SELECT count(*) FROM patterns").fetchone()[0] == 0
    assert staging.imported_pattern(config, staged.id) is None


def test_commit_with_missing_uploads(config, conn):
    staged = stage(config, conn, pdfs.a4_pdf(), "a.pdf")
    shutil.rmtree(config.staging_dir / staged.upload_id)
    result = bulk_import.commit_row(conn, config, spec("Ella", [(staged, "pattern")]))
    assert result.status == bulk_import.MISSING_UPLOADS
    assert result.missing == [staged.id]
    assert conn.execute("SELECT count(*) FROM tags WHERE slug IS NULL").fetchone()[0] == 0


def test_cover_failure_is_a_warning(config, conn, monkeypatch):
    staged = stage(config, conn, pdfs.a4_pdf(), "a.pdf")

    def broken(path, file_type, name=None):
        raise covers.CoverError(name or "x")

    monkeypatch.setattr(covers, "make_cover", broken)
    result = bulk_import.commit_row(conn, config, spec("Ella", [(staged, "pattern")], staged))
    assert result.status == bulk_import.IMPORTED
    assert result.warning == bulk_import.MSG_COVER_FAILED
    assert patterns.detail(conn, result.pattern_id)["cover"] is None


def test_load_sources(config, conn):
    data = pdfs.a4_pdf(pages=2)
    existing = create_pattern(conn, config, "Stará", files={"old.pdf": data})
    dup = staging.save_upload(config, conn, _bytes(data), "kopie.pdf")
    fresh = staging.save_upload(config, conn, _bytes(pdfs.a0_pdf()), "nový.pdf")
    picked = [
        {"path": "R/kopie.pdf", "size": 1, "upload_id": dup.upload_id},
        {"path": "R/nový.pdf", "size": 1, "upload_id": fresh.upload_id},
        {"path": "R/zmizel.pdf", "size": 1, "upload_id": "f" * 32},
        {"path": "R/vadný.pdf", "error": "PDF je poškozený."},
        {"path": "R/čeká.pdf", "size": "x"},
    ]
    sources, expired = bulk_import.load_sources(conn, config, picked)
    assert expired == ["R/zmizel.pdf"]
    by_path = {s["path"]: s for s in sources}
    (dup_file,) = by_path["R/kopie.pdf"]["upload"]["files"]
    assert [d["pattern_id"] for d in dup_file["duplicates"]] == [existing]
    assert by_path["R/zmizel.pdf"]["upload"] is None
    assert by_path["R/vadný.pdf"]["upload"]["error"] == "PDF je poškozený."
    assert by_path["R/čeká.pdf"]["size"] is None
    # After a commit the file is marked imported and doesn't count as its own duplicate.
    (fresh_file,) = fresh.files
    result = bulk_import.commit_row(conn, config, {"name": "Nový", "files": [
        {"staged_id": fresh_file.id}]})
    sources, _ = bulk_import.load_sources(conn, config, picked)
    tree = importer.group_files(sources)
    rows = {r.key: r for r in importer.propose(tree).rows}
    assert rows["R/nový.pdf"].status == importer.DONE
    assert rows["R/nový.pdf"].pattern_id == result.pattern_id
    assert rows["R/nový.pdf"].files[0].file.duplicates == []
    assert rows["R/kopie.pdf"].status == importer.EXCLUDED  # duplicate starts unticked
    assert rows["R/čeká.pdf"].status == importer.PENDING
    assert tree.upload == ["R/zmizel.pdf", "R/čeká.pdf"]


def test_summary_text():
    assert bulk_import.summary_text(18, 2) == "18 importováno, 2 selhaly"
    assert bulk_import.summary_text(1, 0, 5) == "1 importován, 0 selhalo, 5 přeskočeno"


def _bytes(data):
    import io

    return io.BytesIO(data)
