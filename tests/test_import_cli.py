"""`robeward import` (bulk import from the command line)."""

from __future__ import annotations

import logging
import os
import shutil

import pytest

from robeward.models import files, patterns, tags
from tests.pdfs import A0, A4, LETTER, make_pdf


@pytest.fixture
def run(config, monkeypatch, capsys):
    from robeward.__main__ import main

    # main() installs logging handlers bound to the captured stderr; restore them.
    root = logging.getLogger()
    monkeypatch.setattr(root, "handlers", list(root.handlers))
    monkeypatch.setattr(root, "level", root.level)
    monkeypatch.setenv("ROBEWARD_DATA_DIR", str(config.data_path))
    monkeypatch.setenv("ROBEWARD_CONFIG", str(config.data_path / "none.toml"))

    def run(*argv):
        code = main(["import", *map(str, argv)])
        return code, capsys.readouterr().out

    return run


@pytest.fixture
def tree(tmp_path):
    """A folder with two pattern subfolders, a loose PDF and some noise."""
    root = tmp_path / "Patterns"
    make_pdf(root / "Ella Dress" / "Ella_Instructions.pdf", pages=3)
    make_pdf(root / "Ella Dress" / "A0" / "Ella_A0.pdf", size_mm=A0)
    make_pdf(root / "Ella Dress" / "Ella_A4.pdf", pages=5)
    make_pdf(root / "Coat" / "coat.PDF", size_mm=LETTER)
    make_pdf(root / "Wrap_Top_projector.pdf", size_mm=A4, pages=2, landscape=True)
    (root / "readme.txt").write_text("hello")
    (root / "Empty").mkdir()
    (root / ".DS_Store").write_bytes(b"x")
    return root


def all_patterns(conn):
    return {p["name"]: p for p in patterns.list_patterns(conn)}


def snapshot(root):
    return {p: p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def test_import_folder(run, conn, tree):
    before = snapshot(tree)
    code, out = run(tree, "--designer", "Named", "--garment-type", "dress",
                    "--garment-type", "Gown", "--audience", "Women", "--tag", "summer")
    assert code == 0, out
    assert "Imported 3 patterns" in out
    assert "Skipped 2 other files" in out and "readme.txt: not a PDF" in out
    found = all_patterns(conn)
    assert set(found) == {"Ella Dress", "Coat", "Wrap Top"}
    ella = found["Ella Dress"]
    assert ella["designer"] == "Named"
    roles = {f["original_filename"]: f["role"] for f in files.list_files(conn, ella["id"])}
    assert roles == {"Ella_Instructions.pdf": "instructions", "Ella_A0.pdf": "copyshop",
                     "Ella_A4.pdf": "print"}
    assert [f["role"] for f in files.list_files(conn, found["Wrap Top"]["id"])] == ["projector"]
    ptags = tags.pattern_tags(conn, ella["id"])
    assert [t["slug"] for t in ptags["garment_type"]][:1] == ["dress"]
    assert [t["display_name"] for t in ptags["garment_type"]] == ["Dress", "Gown"]
    assert [t["slug"] for t in ptags["audience"]] == ["women"]  # matched, not created
    assert [t["name"] for t in ptags["general"]] == ["summer"]
    # The tags exist once even though three patterns used them.
    assert len([t for t in tags.list_tags(conn, "general") if t["name"] == "summer"]) == 1
    assert snapshot(tree) == before  # originals untouched


def test_dry_run_changes_nothing(run, conn, config, tree):
    code, out = run(tree, "--dry-run", "--tag", "new-tag")
    assert code == 0, out
    assert "Dry run: would import 3 patterns" in out
    assert "[copyshop] Ella Dress/A0/Ella_A0.pdf" in out
    assert patterns.list_patterns(conn) == []
    assert tags.find_tag(conn, "general", "new-tag") is None
    assert not any(config.staging_path.iterdir())


def test_duplicates_are_skipped(run, conn, tree, tmp_path):
    assert run(tree)[0] == 0
    copy = tmp_path / "copy"
    (copy / "Ella again").mkdir(parents=True)
    shutil.copy(tree / "Ella Dress" / "A0" / "Ella_A0.pdf", copy / "Ella again")
    make_pdf(copy / "Ella again" / "new.pdf", pages=7)
    make_pdf(copy / "dup1.pdf", pages=9)
    shutil.copy(copy / "dup1.pdf", copy / "dup2.pdf")  # duplicate within the batch
    code, out = run(copy, tree / "Coat" / "coat.PDF")
    assert code == 0, out
    assert "Imported 2 patterns" in out  # Ella again (new.pdf only), dup1
    assert "Skipped 3 duplicate files" in out
    assert "already in the library" in out and "same file as dup1.pdf" in out
    again = all_patterns(conn)["Ella again"]
    assert [f["original_filename"] for f in files.list_files(conn, again["id"])] == ["new.pdf"]
    assert len(patterns.list_patterns(conn)) == 5


def test_loose_file_arguments_and_errors(run, conn, tmp_path):
    a = make_pdf(tmp_path / "in" / "Sailor_Pants_A4.pdf")
    bad = tmp_path / "in" / "broken.pdf"
    bad.write_bytes(b"%PDF-1.4 garbage")
    code, out = run(a, bad, tmp_path / "missing")
    assert code == 1
    assert "Imported 1 patterns" in out
    assert "Errors: 2" in out and "no such file or directory" in out
    assert set(all_patterns(conn)) == {"Sailor Pants"}


def test_loose_files_with_the_same_name(run, conn, tmp_path):
    a = make_pdf(tmp_path / "a" / "Top.pdf")
    b = make_pdf(tmp_path / "b" / "Top.pdf", pages=2)
    code, out = run(a, b)
    assert code == 0 and "Imported 2 patterns" in out
    assert len(patterns.list_patterns(conn)) == 2


def test_failure_in_one_pattern_does_not_stop_others(run, conn, config, tmp_path, monkeypatch):
    from robeward import bulk_import

    make_pdf(tmp_path / "in" / "Good" / "a.pdf")
    make_pdf(tmp_path / "in" / "Bad" / "b.pdf", pages=2)
    real = bulk_import.import_row

    def flaky(conn, config, row):
        if row.name == "Bad":
            raise RuntimeError("disk full")
        return real(conn, config, row)

    monkeypatch.setattr(bulk_import, "import_row", flaky)
    code, out = run(tmp_path / "in")
    assert code == 1
    assert "Bad: disk full" in out
    assert set(all_patterns(conn)) == {"Good"}
    assert not any(config.staging_path.iterdir())  # staged copies discarded


def test_overlong_tag_rejected(run, tmp_path):
    a = make_pdf(tmp_path / "x.pdf")
    code, _out = run(a, "--tag", "x" * 100)
    assert code == 2


@pytest.mark.skipif(os.name != "posix", reason="non-UTF-8 filenames need a POSIX filesystem")
def test_non_utf8_filenames(run, conn, tmp_path):
    root = os.fsencode(tmp_path / "in")
    os.makedirs(root + b"/Ordner_\xe4")
    os.rename(make_pdf(tmp_path / "a.pdf"), root + b"/Kleid_f\xfcr.pdf")
    os.rename(make_pdf(tmp_path / "b.pdf", pages=2), root + b"/Ordner_\xe4/a.pdf")
    with open(root + b"/kaputt_\xe9.pdf", "wb") as f:
        f.write(b"%PDF-1.4 garbage")
    code, out = run(tmp_path / "in")
    assert "Imported 2 patterns" in out and "Errors: 1" in out
    names = set(all_patterns(conn))
    assert names == {"Kleid f\ufffdr", "Ordner_\ufffd"}
    for p in patterns.list_patterns(conn):
        for f in files.list_files(conn, p["id"]):
            f["original_filename"].encode("utf-8")
