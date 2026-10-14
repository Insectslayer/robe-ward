"""`robeward check [--fix]` and `robeward thumbs [--rebuild]`."""

from __future__ import annotations

import logging

import pytest

from robeward import integrity, storage, thumbs
from robeward.db import transaction
from robeward.models import files, patterns
from tests.pdfs import make_pdf


@pytest.fixture
def run(config, monkeypatch, capsys):
    from robeward.__main__ import main

    root = logging.getLogger()
    monkeypatch.setattr(root, "handlers", list(root.handlers))
    monkeypatch.setattr(root, "level", root.level)
    monkeypatch.setenv("ROBEWARD_DATA_DIR", str(config.data_path))
    monkeypatch.setenv("ROBEWARD_CONFIG", str(config.data_path / "none.toml"))

    def run(*argv):
        code = main([*map(str, argv)])
        return code, capsys.readouterr().out

    return run


@pytest.fixture
def library(run, conn, tmp_path):
    """Two imported patterns: "Ella" (2 files, 2 pages each) and "Coat" (1 file)."""
    src = tmp_path / "src"
    make_pdf(src / "Ella" / "Ella_instructions.pdf", pages=2)
    make_pdf(src / "Ella" / "Ella_A4.pdf", pages=2)
    make_pdf(src / "Coat.pdf")
    code, out = run("import", src)
    assert code == 0, out
    return {p["name"]: p["id"] for p in patterns.list_patterns(conn)}


def pattern_files(conn, pid):
    return files.list_files(conn, pid)


def test_check_clean(run, library):
    code, out = run("check")
    assert code == 0
    assert "No problems found" in out


def test_check_and_fix(run, conn, config, library):
    ella, coat = library["Ella"], library["Coat"]
    ella_files = pattern_files(conn, ella)
    # 1. A stored file goes missing.
    missing = ella_files[0]
    storage.library_file(config, missing["stored_path"]).unlink()
    # 2. Files and directories without DB rows.
    stray_file = storage.pattern_files_dir(config, coat) / "999-stray.pdf"
    stray_file.write_bytes(b"%PDF-")
    stray_dir = config.library_path / "4242"
    (stray_dir / "files").mkdir(parents=True)
    junk = config.library_path / "notes.txt"
    junk.write_text("x")
    stale_thumbs = config.cache_path / "thumbs" / "777"
    stale_thumbs.mkdir(parents=True)
    # 3. A chart row for a size the pattern no longer has.
    size_id = conn.execute("SELECT id FROM sizes ORDER BY id LIMIT 1").fetchone()[0]
    mtype = conn.execute("SELECT id FROM measurement_types ORDER BY id LIMIT 1").fetchone()[0]
    with transaction(conn):
        conn.execute("INSERT INTO pattern_measurements VALUES (?, ?, ?, 90)",
                     (coat, size_id, mtype))
        # 4. An uploaded cover that is missing on disk.
        conn.execute("UPDATE patterns SET cover_source = 'upload' WHERE id = ?", (ella,))
    # A file outside the data dir that a symlink in the library points to.
    outside = config.data_path.parent / "outside.pdf"
    outside.write_bytes(b"keep me")
    link = config.library_path / "link"
    link.symlink_to(outside)

    code, out = run("check")
    assert code == 1
    assert f"file {missing['id']} is missing" in out
    assert "999-stray.pdf" in out and "4242" in out and "notes.txt" in out
    assert "777" in out and "link" in out
    assert "size chart has a row" in out
    assert f"pattern {ella}: uploaded cover image is missing" in out
    report = integrity.check(conn, config)
    assert {p.kind for p in report.problems} == {
        integrity.MISSING_FILE, integrity.ORPHAN_PATH, integrity.STALE_CHART,
        integrity.MISSING_COVER}
    # Without --fix nothing changes.
    assert stray_file.exists() and stray_dir.exists()

    code, out = run("check", "--fix")
    assert code == 0, out
    assert "fixed:" in out
    assert not stray_file.exists() and not stray_dir.exists() and not junk.exists()
    assert not stale_thumbs.exists() and not link.exists()
    assert outside.read_bytes() == b"keep me"
    assert [f["id"] for f in pattern_files(conn, ella)] == [ella_files[1]["id"]]
    assert storage.library_file(config, ella_files[1]["stored_path"]).is_file()
    assert conn.execute("SELECT COUNT(*) FROM pattern_measurements").fetchone()[0] == 0
    assert patterns.get_pattern(conn, ella)["cover_source"] == "auto"
    # Everything that belongs stays.
    assert len(pattern_files(conn, coat)) == 1

    code, out = run("check")
    assert code == 0 and "No problems found" in out


def test_check_keeps_valid_uploaded_cover_and_chart(run, conn, config, library):
    coat = library["Coat"]
    cover = storage.cover_path(config, coat)
    cover.parent.mkdir(parents=True)
    cover.write_bytes(b"webp")
    size_id = conn.execute("SELECT id FROM sizes ORDER BY id LIMIT 1").fetchone()[0]
    mtype = conn.execute("SELECT id FROM measurement_types ORDER BY id LIMIT 1").fetchone()[0]
    with transaction(conn):
        conn.execute("UPDATE patterns SET cover_source = 'upload' WHERE id = ?", (coat,))
        conn.execute("INSERT INTO pattern_sizes VALUES (?, ?)", (coat, size_id))
        conn.execute("INSERT INTO pattern_measurements VALUES (?, ?, ?, 90)",
                     (coat, size_id, mtype))
    assert run("check")[0] == 0
    # A cover image left behind for a pattern on the automatic cover is an orphan.
    with transaction(conn):
        conn.execute("UPDATE patterns SET cover_source = 'auto' WHERE id = ?", (coat,))
    code, out = run("check", "--fix")
    assert "cover.webp" in out and not cover.exists()


def test_check_without_database(run, config):
    config.db_path.unlink(missing_ok=True)
    code, out = run("check")
    assert code == 0 and "nothing to check" in out


def test_thumbs_report_and_rebuild(run, conn, config, library):
    code, out = run("thumbs")
    assert code == 0 and "Thumbnail cache: 0 images" in out
    stale = config.cache_path / "thumbs" / "999" / "p1-160.webp"
    stale.parent.mkdir(parents=True)
    stale.write_bytes(b"x")

    code, out = run("thumbs", "--rebuild")
    assert code == 0, out
    assert not stale.exists()
    all_files = [f for pid in library.values() for f in pattern_files(conn, pid)]
    expected = sum(f["page_count"] * len(thumbs.PREVIEW_WIDTHS) + 1 for f in all_files)
    assert f"Rendered {expected} thumbnails" in out
    for f in all_files:
        for w in (*thumbs.PREVIEW_WIDTHS, thumbs.COVER_WIDTH):
            assert storage.thumb_path(config, f["id"], 1, w).is_file()
    assert thumbs.cache_stats(config)[0] == expected


def test_thumbs_rebuild_reports_failures(run, conn, config, library):
    f = pattern_files(conn, library["Coat"])[0]
    storage.library_file(config, f["stored_path"]).unlink()
    code, out = run("thumbs", "--rebuild")
    assert code == 1
    assert "1 file(s) could not be rendered" in out
