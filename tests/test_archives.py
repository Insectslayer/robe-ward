import pytest

from robeward import archives
from robeward.filetypes import RejectedFile
from tests import pdfs

MB = 1024 * 1024


def unpack(tmp_path, data, **kwargs):
    src = pdfs.write(tmp_path / "in" / "archive.bin", data)
    kwargs.setdefault("max_bytes", 50 * MB)
    return archives.unpack(src, tmp_path / "out", **kwargs)


def rel_paths(result):
    return sorted(f.rel_path for f in result.files)


def test_zip_with_folders(tmp_path):
    result = unpack(tmp_path, pdfs.zip_bytes({
        "Ella/": b"",
        "Ella/navod.pdf": pdfs.a4_pdf(),
        "Ella/A0/strih.pdf": pdfs.a0_pdf(),
        "cover.jpg": pdfs.jpeg_bytes(),
    }))
    assert rel_paths(result) == ["Ella/A0/strih.pdf", "Ella/navod.pdf", "cover.jpg"]
    for f in result.files:
        assert f.path.parent == tmp_path / "out"
        assert f.path.read_bytes()[:4] in (b"%PDF", b"\xff\xd8\xff\xe0")
    assert result.skipped == []


@pytest.mark.parametrize("mode", ["w", "w:gz", "w:bz2", "w:xz"])
def test_tar_formats(tmp_path, mode):
    result = unpack(tmp_path, pdfs.tar_bytes({"a/b.txt": b"hello"}, mode=mode))
    assert rel_paths(result) == ["a/b.txt"]
    assert result.files[0].path.read_bytes() == b"hello"


def test_unsafe_names_never_escape(tmp_path):
    result = unpack(tmp_path, pdfs.zip_bytes({
        "../evil.txt": b"x",
        "a/../../evil2.txt": b"x",
        "/abs/path.txt": b"x",
        "C:\\win\\file.txt": b"x",
        "ok.txt": b"x",
    }))
    assert rel_paths(result) == ["abs/path.txt", "ok.txt", "win/file.txt"]
    assert {s.reason for s in result.skipped} == {archives.SKIP_UNSAFE}
    assert len(result.skipped) == 2
    assert not (tmp_path / "evil.txt").exists()
    assert not (tmp_path / "in" / "evil2.txt").exists()
    assert all(p.parent == tmp_path / "out" for p in (tmp_path / "out").iterdir())


def test_tar_unsafe_entries(tmp_path):
    result = unpack(tmp_path, pdfs.tar_bytes(
        {"../evil.txt": b"x", "ok.txt": b"x"},
        symlinks={"link.txt": "/etc/passwd"},
        hardlinks={"hard.txt": "ok.txt"},
        devices=["dev/tty"],
    ))
    assert rel_paths(result) == ["ok.txt"]
    reasons = {s.name: s.reason for s in result.skipped}
    assert reasons["link.txt"] == archives.SKIP_LINK
    assert reasons["hard.txt"] == archives.SKIP_LINK
    assert reasons["dev/tty"] == archives.SKIP_LINK


def test_zip_symlink_skipped(tmp_path):
    result = unpack(tmp_path, pdfs.zip_bytes({"a.txt": b"a"}, symlinks={"l.txt": "/etc/passwd"}))
    assert rel_paths(result) == ["a.txt"]
    assert result.skipped == [archives.Skipped("l.txt", archives.SKIP_LINK)]


def test_hidden_files_skipped(tmp_path):
    result = unpack(tmp_path, pdfs.zip_bytes({
        "__MACOSX/._a.pdf": b"x",
        "a/.DS_Store": b"x",
        "a/._b.pdf": b"x",
        "Thumbs.db": b"x",
        "a/b.pdf": pdfs.a4_pdf(),
    }))
    assert rel_paths(result) == ["a/b.pdf"]
    assert len(result.skipped) == 4
    assert {s.reason for s in result.skipped} == {archives.SKIP_HIDDEN}


def test_cp852_names(tmp_path):
    data = pdfs.zip_bytes({"Šaty/návod žluťoučký.txt": b"x"}, name_encoding="cp852")
    result = unpack(tmp_path, data)
    assert rel_paths(result) == ["Šaty/návod žluťoučký.txt"]


def test_utf8_names_with_and_without_flag(tmp_path):
    flagged = unpack(tmp_path / "1", pdfs.zip_bytes({"Šaty/návod.txt": b"x"}))
    assert rel_paths(flagged) == ["Šaty/návod.txt"]
    unflagged = unpack(tmp_path / "2", pdfs.zip_bytes({"Šaty/návod.txt": b"x"},
                                                       name_encoding="utf-8"))
    assert rel_paths(unflagged) == ["Šaty/návod.txt"]


def test_nested_archives(tmp_path):
    inner = pdfs.tar_bytes({"strih.pdf": pdfs.a4_pdf()}, mode="w:gz")
    result = unpack(tmp_path, pdfs.zip_bytes({
        "Named/Ella.tar.gz": inner,
        "Named/Kalle.zip": pdfs.zip_bytes({"A0/kalle.pdf": pdfs.a0_pdf()}),
    }))
    assert rel_paths(result) == ["Named/Ella/strih.pdf", "Named/Kalle/A0/kalle.pdf"]
    # Nested archives aren't kept on disk.
    assert sorted(p.name.split("-", 1)[1] for p in (tmp_path / "out").iterdir()) == [
        "kalle.pdf", "strih.pdf"]


def test_nesting_depth_limit(tmp_path):
    result = unpack(tmp_path, pdfs.nested_zip(4))
    assert rel_paths(result) == ["file-2.txt", "level-2/file-3.txt", "level-2/level-3/file-4.txt"]
    assert result.skipped == [
        archives.Skipped("level-2/level-3/level-4.zip", archives.SKIP_TOO_DEEP)]
    ok = unpack(tmp_path / "b", pdfs.nested_zip(3))
    assert "level-2/level-3/navod.pdf" in rel_paths(ok)


def test_size_limit_stops_zip_bomb(tmp_path):
    with pytest.raises(RejectedFile) as info:
        unpack(tmp_path, pdfs.zip_bomb(5 * MB), max_bytes=MB)
    assert "1 MB" in info.value.message
    # Stopped while streaming: nothing near the full size was written.
    written = sum(p.stat().st_size for p in (tmp_path / "out").iterdir())
    assert written <= 2 * MB


def test_size_limit_counts_nested_content(tmp_path):
    inner = pdfs.zip_bytes({"a.bin": b"\x00" * (MB // 2), "b.bin": b"\x00" * (MB // 2)})
    data = pdfs.zip_bytes({"one.zip": inner, "two.zip": inner})
    with pytest.raises(RejectedFile):
        unpack(tmp_path, data, max_bytes=int(1.5 * MB))
    assert len(unpack(tmp_path / "ok", data, max_bytes=3 * MB).files) == 4


def test_entry_limit(tmp_path):
    data = pdfs.zip_bytes({f"f{i}.txt": b"x" for i in range(30)})
    with pytest.raises(RejectedFile) as info:
        unpack(tmp_path, data, max_entries=20)
    assert "20" in info.value.message


def test_encrypted_zip_rejected(tmp_path):
    with pytest.raises(RejectedFile) as info:
        unpack(tmp_path, pdfs.zip_bytes({"a.txt": b"x"}, encrypted_flag=True))
    assert info.value.message == archives.MSG_ENCRYPTED


def test_corrupt_archive_rejected(tmp_path):
    data = pdfs.zip_bytes({"a.txt": b"hello" * 1000})
    with pytest.raises(RejectedFile):
        unpack(tmp_path, data[:-30])
    tar = pdfs.tar_bytes({"a.txt": bytes(range(256)) * 400}, mode="w:gz")
    with pytest.raises(RejectedFile):
        unpack(tmp_path / "t", tar[: len(tar) // 2])


@pytest.mark.parametrize(
    ("name", "stem"),
    [("Ella.zip", "Ella"), ("x.tar.gz", "x"), ("y.TGZ", "y"), ("dir/z.tar", "z"),
     ("noext", "noext"), ("a.b.zip", "a.b")],
)
def test_archive_stem(name, stem):
    assert archives.archive_stem(name) == stem
