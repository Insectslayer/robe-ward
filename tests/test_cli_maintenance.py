"""``robeward check``, ``thumbs`` and ``reindex`` (SPEC §11)."""

import os

import pytest

from robeward import __main__ as cli
from robeward import integrity, thumbs
from robeward.models import files as files_model
from tests import pdfs
from tests.helpers import create_pattern


@pytest.fixture
def run(config, monkeypatch, tmp_path, capsys):
    """Run the CLI against the test data dir; returns (exit code, stdout)."""
    monkeypatch.setenv("ROBEWARD_DATA_DIR", str(config.data_path))
    config_file = tmp_path / "config.toml"  # doesn't exist: defaults

    def invoke(*argv: str) -> tuple[int, str]:
        capsys.readouterr()
        code = cli.main(["--config", str(config_file), *argv])
        return code, capsys.readouterr().out

    return invoke


@pytest.fixture
def library(conn, config):
    """A pattern with a 2-page PDF, an image, a text file and a cover."""
    pid = create_pattern(conn, config, "Ella",
                         files={"návod.pdf": pdfs.a4_pdf(pages=2), "foto.png": pdfs.png_bytes(),
                                "poznámky.txt": pdfs.utf8_text()},
                         cover="foto.png")
    return {r["original_filename"] if r["kind"] != "cover" else "cover": r
            for r in files_model.list_files(conn, pid)} | {"pid": pid}


def test_commands_are_registered():
    cli._load_plugins()
    assert {"check", "thumbs", "reindex"} <= set(cli.COMMANDS)


def test_check_clean(run, config, library):
    assert thumbs.thumbnail_path(config, library["návod.pdf"], 1, 160) is not None
    code, out = run("check")
    assert code == 0
    assert out.startswith("V pořádku")


def test_check_missing_database(run, config):
    config.db_path.unlink(missing_ok=True)
    code, _ = run("check")
    assert code == 2


def test_check_reports_and_fixes(run, conn, config, library):
    pdf = library["návod.pdf"]
    # A row whose file is gone (with cached thumbnails).
    assert thumbs.thumbnail_path(config, pdf, 1, 160) is not None
    files_model.file_abspath(config, pdf).unlink()
    # Files in the library without rows, a stray directory and a pattern dir without a pattern.
    files_dir = config.library_dir / str(library["pid"]) / "files"
    (files_dir / "999-cizí.pdf").write_bytes(b"%PDF-")
    (files_dir / ".tmp-abc").write_bytes(b"x")
    (config.library_dir / str(library["pid"]) / "jiné").mkdir()
    (config.library_dir / "777" / "files").mkdir(parents=True)
    (config.library_dir / "777" / "files" / "1-x.pdf").write_bytes(b"x")
    # Thumbnails of a deleted file and a stray file in the cache.
    (config.thumbs_dir / "555").mkdir()
    (config.thumbs_dir / "555" / "p1-160.webp").write_bytes(b"x")
    (config.thumbs_dir / "junk.txt").write_bytes(b"x")

    code, out = run("check")
    assert code == 1
    lines = out.splitlines()
    assert any(line.startswith("Chybí soubor library/") and f"#{pdf['id']}" in line
               and "„návod.pdf“" in line and "„Ella“" in line for line in lines)
    assert "999-cizí.pdf" in out and ".tmp-abc" in out
    assert "Složka navíc ve složce střihu: library/1/jiné" in out
    assert "Složka bez střihu v databázi: library/777" in out
    assert f"Náhledy neexistujícího souboru: cache/thumbs/{pdf['id']}" in out
    assert "cache/thumbs/555" in out and "cache/thumbs/junk.txt" in out
    assert "Nalezené problémy: 8." in out
    assert "robeward check --fix" in out
    # Nothing was changed without --fix.
    assert (files_dir / "999-cizí.pdf").exists()
    assert files_model.get_file(conn, pdf["id"]) is not None

    code, out = run("check", "--fix")
    assert code == 1
    assert f"Smazán záznam souboru #{pdf['id']}." in out
    assert "Odstraněno (soubor): library/" in out
    assert "Opraveno." in out
    assert files_model.get_file(conn, pdf["id"]) is None
    assert not (files_dir / "999-cizí.pdf").exists()
    assert not (config.library_dir / "777").exists()
    assert not (config.thumbs_dir / "555").exists()
    # The good files are untouched.
    for name in ("foto.png", "poznámky.txt", "cover"):
        assert files_model.file_abspath(config, library[name]).is_file()

    code, out = run("check")
    assert code == 0, out


def test_fix_removes_symlinks_without_following(run, config, library, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_bytes(b"keep")
    files_dir = config.library_dir / str(library["pid"]) / "files"
    os.symlink(outside, files_dir / "link-dir")
    os.symlink(outside / "keep.txt", config.thumbs_dir / "123")
    os.symlink(outside, config.library_dir / "888")

    code, out = run("check")
    assert code == 1
    assert "Symbolický odkaz bez záznamu v databázi" in out

    code, out = run("check", "--fix")
    assert "Odstraněno (symbolický odkaz)" in out
    assert not os.path.lexists(files_dir / "link-dir")
    assert not os.path.lexists(config.thumbs_dir / "123")
    assert not os.path.lexists(config.library_dir / "888")
    assert (outside / "keep.txt").read_bytes() == b"keep"


def test_stored_symlink_counts_as_missing(conn, config, library, tmp_path):
    image = library["foto.png"]
    path = files_model.file_abspath(config, image)
    target = tmp_path / "elsewhere.png"
    path.rename(target)
    os.symlink(target, path)
    problems = integrity.find_problems(conn, config)
    assert [p.kind for p in problems] == [integrity.MISSING_FILE, integrity.ORPHAN_FILE]
    integrity.fix(conn, config, problems)
    assert not os.path.lexists(path)
    assert target.exists()
    assert integrity.find_problems(conn, config) == []


def test_thumbs_size_and_rebuild(run, config, library):
    stale = config.thumbs_dir / "4242"
    stale.mkdir()
    (stale / "p1-160.webp").write_bytes(b"x" * 100)
    code, out = run("thumbs")
    assert code == 0
    assert out.startswith("Mezipaměť náhledů: 100 B")

    code, out = run("thumbs", "--rebuild")
    assert code == 0, out
    assert not stale.exists()
    pdf, cover = library["návod.pdf"], library["cover"]
    pdf_dir = config.thumbs_dir / str(pdf["id"])
    assert sorted(p.name for p in pdf_dir.iterdir()) == [
        "p1-160.webp", "p1-320.webp", "p2-160.webp", "p2-320.webp"]
    assert [p.name for p in (config.thumbs_dir / str(cover["id"])).iterdir()] == ["p1-640.webp"]
    # Images and text files have no strip thumbnails.
    assert not (config.thumbs_dir / str(library["foto.png"]["id"])).exists()
    assert "Vykresleno: 5 náhledů" in out
    assert "Ella – návod.pdf: 4 náhledy" in out


def test_reindex(run, conn, config, library):
    conn.execute("INSERT INTO patterns_fts (patterns_fts) VALUES ('delete-all')")
    code, out = run("reindex")
    assert code == 0
    assert out.strip() == "Vyhledávací index obnoven: 1 střih."
    hits = conn.execute("SELECT rowid FROM patterns_fts WHERE patterns_fts MATCH 'ella'")
    assert [r[0] for r in hits] == [library["pid"]]
