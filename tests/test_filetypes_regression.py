"""Archives with an uncompressed PDF near the start must still be recognised as archives."""

import io
import tarfile
import zipfile

from robeward import filetypes
from tests import pdfs


def _stored_zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("Mikina/návod.pdf", pdfs.a4_pdf())
        zf.writestr("Mikina/A0.pdf", pdfs.a0_pdf())
    return buf.getvalue()


def _plain_tar() -> bytes:
    buf = io.BytesIO()
    data = pdfs.a4_pdf()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        info = tarfile.TarInfo("Mikina/návod.pdf")
        info.size = len(data)
        tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def test_stored_zip_with_pdf_is_an_archive(tmp_path):
    data = _stored_zip()
    assert b"%PDF-" in data[:1024]
    path = tmp_path / "x.zip"
    path.write_bytes(data)
    assert filetypes.sniff(path, "x.zip") == filetypes.FileType.ZIP


def test_plain_tar_with_pdf_is_an_archive(tmp_path):
    path = tmp_path / "x.tar"
    path.write_bytes(_plain_tar())
    assert filetypes.sniff(path, "x.tar") == filetypes.FileType.TAR


def test_staged_zip_yields_both_pdfs(config, conn):
    from robeward import staging

    result = staging.save_upload(config, conn, io.BytesIO(_stored_zip()), "Mikina Bruno.zip")
    assert result.error is None
    assert sorted(f.original_name for f in result.files) == ["A0.pdf", "návod.pdf"]
