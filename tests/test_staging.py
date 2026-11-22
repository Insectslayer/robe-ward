import io

import pytest

from robeward import db, staging
from tests import pdfs


def save(config, conn, data, name, rel_path=None):
    return staging.save_upload(config, conn, io.BytesIO(data), name, rel_path)


def test_plain_pdf(config, conn):
    result = save(config, conn, pdfs.a4_pdf(pages=2), "Ella návod.pdf",
                  "Střihy/Ella/Ella návod.pdf")
    assert result.error is None
    (staged,) = result.files
    assert staged.id == result.upload_id
    assert staged.original_name == "Ella návod.pdf"
    assert staged.rel_path == "Střihy/Ella/Ella návod.pdf"
    assert staged.type == "pdf"
    assert staged.page_count == 2
    assert staged.paper_size == "A4"
    assert staged.suggested_kind == "instructions"
    assert len(staged.sha256) == 64
    assert staged.size_bytes == staged.path.stat().st_size
    assert staged.duplicates == []
    data = staged.as_dict()
    assert "path" not in data and data["accepted_kinds"] == ["instructions", "pattern", "other"]
    # Round trip through meta.json.
    again = staging.get_staged(config, staged.id)
    assert again == staged


def test_archive_becomes_folder(config, conn):
    data = pdfs.zip_bytes({
        "A0/strih.pdf": pdfs.a0_pdf(),
        "cover.jpg": pdfs.jpeg_bytes(),
        "readme.exe": b"MZ\x00\x00",
        ".DS_Store": b"x",
        "bad.pdf": pdfs.broken_pdf(),
    })
    result = save(config, conn, data, "Ella.zip", "Named/Ella.zip")
    assert result.error is None
    assert sorted(f.rel_path for f in result.files) == ["Named/Ella/A0/strih.pdf",
                                                       "Named/Ella/cover.jpg"]
    assert all(f.id.startswith(result.upload_id + ".") for f in result.files)
    strih = next(f for f in result.files if f.original_name == "strih.pdf")
    assert strih.paper_size == "A0" and strih.suggested_kind == "pattern"
    skipped = {s["name"]: s["reason"] for s in result.skipped}
    assert skipped["Named/Ella/readme.exe"] == staging.SKIP_UNSUPPORTED
    assert "poškozený" in skipped["Named/Ella/bad.pdf"]
    assert "Named/Ella/.DS_Store" in skipped
    upload_dir = config.staging_dir / result.upload_id / "files"
    assert sorted(p.name for p in upload_dir.iterdir()) == ["0001-strih.pdf", "0002-cover.jpg"]
    for f in result.files:
        assert staging.get_staged(config, f.id) == f
    assert len(staging.get_upload(config, result.upload_id).files) == 2


@pytest.mark.parametrize(
    ("data", "name", "fragment"),
    [
        (b"MZ\x90\x00", "setup.exe", "Nepodporovaný"),
        (pdfs.broken_pdf(), "x.pdf", "poškozený"),
        (pdfs.zip_bytes({"a.txt": b"x"}, encrypted_flag=True), "x.zip", "zašifrovaný"),
        (pdfs.zip_bytes({"a.exe": b"MZ"}), "x.zip", "žádné podporované"),
        (pdfs.png_bytes(), ".hidden.png", "Skrytý"),
    ],
)
def test_rejected_uploads(config, conn, data, name, fragment):
    result = save(config, conn, data, name)
    assert result.error and fragment in result.error
    assert result.files == []
    assert list(config.staging_dir.iterdir()) == []


def test_upload_size_limit(config, conn):
    config.max_upload_mb = 1
    result = save(config, conn, b"x" * (1024 * 1024 + 1), "big.txt")
    assert result.error == "Soubor je příliš velký (nejvýše 1 MB)."
    bomb = save(config, conn, pdfs.zip_bomb(2 * 1024 * 1024), "bomb.zip")
    assert "1 MB" in bomb.error
    assert list(config.staging_dir.iterdir()) == []


def test_save_from_path(config, conn, tmp_path):
    src = pdfs.write(tmp_path / "x.txt", pdfs.cp1250_text())
    result = staging.save_upload(config, conn, src, "Poznámky.txt")
    assert result.files[0].type == "txt" and src.exists()


def test_duplicates(config, conn):
    data = pdfs.a4_pdf()
    first = save(config, conn, data, "a.pdf").files[0]
    now = db.now()
    for name, deleted in (("Ella", None), ("Kalle", now)):
        pid = conn.execute(
            "INSERT INTO patterns (name, created_at, updated_at, deleted_at) VALUES (?, ?, ?, ?)",
            (name, now, now, deleted)).lastrowid
        for kind in ("pattern", "other", "cover"):
            conn.execute(
                "INSERT INTO pattern_files (pattern_id, kind, stored_path, sha256, added_at) "
                "VALUES (?, ?, 'x', ?, ?)", (pid, kind, first.sha256, now))
    second = save(config, conn, data, "b.pdf").files[0]
    assert [(d["pattern_name"], d["in_trash"]) for d in second.duplicates] == [
        ("Ella", False), ("Kalle", True)]


@pytest.mark.parametrize("bad", ["", "../x", "..", "0" * 31, "0" * 32 + "/../x", "0" * 32 + ".0",
                                 "0" * 32 + ".a", "/etc/passwd", "A" * 32])
def test_invalid_ids(config, bad):
    assert staging.get_staged(config, bad) is None
    assert staging.imported_pattern(config, bad) is None
    staging.mark_imported(config, bad, 1)  # no-op, no error


def test_missing_uploads(config, conn):
    staged = save(config, conn, pdfs.png_bytes(), "a.png").files[0]
    with pytest.raises(staging.MissingUploads) as info:
        staging.require_staged(config, [staged.id, "f" * 32])
    assert info.value.staged_ids == ["f" * 32]
    assert set(staging.require_staged(config, [staged.id])) == {staged.id}


def test_import_markers(config, conn):
    result = save(config, conn, pdfs.zip_bytes({"a.png": pdfs.png_bytes(),
                                                "b.pdf": pdfs.a4_pdf()}), "x.zip")
    a, b = result.files
    assert staging.imported_pattern(config, a.id) is None
    staging.mark_imported(config, a.id, 42)
    assert staging.imported_pattern(config, a.id) == 42
    assert staging.imported_pattern(config, b.id) is None
    plain = save(config, conn, pdfs.png_bytes(), "a.png").files[0]
    staging.mark_imported(config, plain.id, 7)
    assert staging.imported_pattern(config, plain.id) == 7


def test_upload_endpoint(client, config):
    resp = client.post("/uploads", files={"file": ("Ella návod.pdf", pdfs.a4_pdf(), "x/y")},
                       data={"rel_path": "Ella/Ella návod.pdf"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["error"] is None and body["skipped"] == []
    (f,) = body["files"]
    assert f["rel_path"] == "Ella/Ella návod.pdf"
    assert f["type"] == "pdf" and f["suggested_kind"] == "instructions"
    assert f["paper_size"] == "A4" and f["page_count"] == 1
    assert staging.get_staged(config, f["id"]) is not None


def test_upload_endpoint_rejects(client):
    resp = client.post("/uploads", files={"file": ("x.pdf", pdfs.broken_pdf(), "application/pdf")})
    assert resp.status_code == 422
    assert resp.json()["error"] == "Soubor PDF je poškozený nebo ho nelze otevřít."
    archive = pdfs.zip_bytes({"a/b.png": pdfs.png_bytes(), "c.exe": b"MZ"})
    resp = client.post("/uploads", files={"file": ("Balík.zip", archive, "application/zip")})
    assert resp.status_code == 200
    body = resp.json()
    assert [f["rel_path"] for f in body["files"]] == ["Balík/a/b.png"]
    assert body["skipped"] == [{"name": "Balík/c.exe", "reason": "nepodporovaný typ souboru"}]
