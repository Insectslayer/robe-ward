"""File serving: raw files with Range, page thumbnails and covers (SPEC §6.2, §8, §10)."""

import io
from urllib.parse import quote

from PIL import Image

from robeward.models import files as files_model
from robeward.models import patterns
from tests import pdfs
from tests.helpers import create_pattern


def file_id(conn, pid, kind=None, name=None) -> int:
    for row in files_model.list_files(conn, pid):
        if (kind is None or row["kind"] == kind) and (name is None
                                                      or row["original_filename"] == name):
            return row["id"]
    raise AssertionError((kind, name))


def webp_size(data: bytes) -> tuple[int, int]:
    with Image.open(io.BytesIO(data)) as im:
        assert im.format == "WEBP"
        return im.size


# --- raw ----------------------------------------------------------------------------------------


def test_raw_pdf_inline_and_download(client, conn, config):
    data = pdfs.a4_pdf(pages=2)
    pid = create_pattern(conn, config, "Ella", files={"Šaty Ella – návod.pdf": data})
    fid = file_id(conn, pid)

    res = client.get(f"/files/{fid}/raw")
    assert res.status_code == 200
    assert res.content == data
    assert res.headers["content-type"] == "application/pdf"
    assert res.headers["x-content-type-options"] == "nosniff"
    assert res.headers["accept-ranges"] == "bytes"
    disposition = res.headers["content-disposition"]
    assert disposition.startswith("inline; ")
    assert f"filename*=UTF-8''{quote('Šaty Ella – návod.pdf', safe='')}" in disposition
    assert 'filename="Saty Ella _ navod.pdf"' in disposition

    res = client.get(f"/files/{fid}/raw?download=1")
    assert res.headers["content-disposition"].startswith("attachment; ")


def test_raw_range_requests(client, conn, config):
    data = pdfs.a4_pdf(pages=3)
    pid = create_pattern(conn, config, "Ella", files={"a.pdf": data})
    fid = file_id(conn, pid)

    res = client.get(f"/files/{fid}/raw", headers={"Range": "bytes=0-99"})
    assert res.status_code == 206
    assert res.content == data[:100]
    assert res.headers["content-range"] == f"bytes 0-99/{len(data)}"
    assert res.headers["content-length"] == "100"

    res = client.get(f"/files/{fid}/raw", headers={"Range": "bytes=-10"})
    assert res.status_code == 206
    assert res.content == data[-10:]

    res = client.get(f"/files/{fid}/raw", headers={"Range": f"bytes={len(data) + 10}-"})
    assert res.status_code == 416


def test_raw_text_charset(client, conn, config):
    pid = create_pattern(conn, config, "Ella", files={
        "návod.txt": pdfs.utf8_text("Žluťoučký kůň"),
        "staré.md": pdfs.cp1250_text("# Šití\nžluťoučký kůň"),
    })
    utf8 = client.get(f"/files/{file_id(conn, pid, name='návod.txt')}/raw")
    assert utf8.headers["content-type"] == "text/plain; charset=utf-8"
    assert utf8.content.decode("utf-8") == "Žluťoučký kůň"
    legacy = client.get(f"/files/{file_id(conn, pid, name='staré.md')}/raw")
    assert legacy.headers["content-type"] == "text/plain; charset=windows-1250"
    assert legacy.text.startswith("# Šití")


def test_raw_image(client, conn, config):
    pid = create_pattern(conn, config, "Ella", files={"foto č.png": pdfs.png_bytes()},
                         cover="foto č.png")
    res = client.get(f"/files/{file_id(conn, pid)}/raw?download=1")
    assert res.headers["content-type"] == "image/png"
    assert "filename*=UTF-8''foto%20%C4%8D.png" in res.headers["content-disposition"]


def test_raw_not_found(client, conn, config):
    assert client.get("/files/999/raw").status_code == 404
    pid = create_pattern(conn, config, "Ella", files={"a.pdf": pdfs.a4_pdf()})
    fid = file_id(conn, pid)
    row = files_model.get_file(conn, fid)
    files_model.file_abspath(config, row).unlink()
    assert client.get(f"/files/{fid}/raw").status_code == 404


def test_files_of_trashed_patterns_are_served(client, conn, config):
    pid = create_pattern(conn, config, "Ella", files={"a.pdf": pdfs.a4_pdf()})
    patterns.trash(conn, pid)
    fid = file_id(conn, pid)
    assert client.get(f"/files/{fid}/raw").status_code == 200
    res = client.get(f"/files/{fid}/preview")
    assert res.status_code == 200
    assert "v koši" in res.text


# --- thumbnails ---------------------------------------------------------------------------------


def test_pdf_page_thumbnails(client, conn, config):
    pid = create_pattern(conn, config, "Ella", files={"a.pdf": pdfs.a4_pdf(pages=2)})
    fid = file_id(conn, pid)
    sha = files_model.get_file(conn, fid)["sha256"]

    res = client.get(f"/files/{fid}/pages/2.webp?w=150")
    assert res.status_code == 200
    assert res.headers["content-type"] == "image/webp"
    assert webp_size(res.content)[0] == 160  # clamped to an allowed width
    assert res.headers["cache-control"] == "private, no-cache"
    etag = res.headers["etag"]
    assert sha[:12] in etag

    res = client.get(f"/files/{fid}/pages/2.webp?w=150", headers={"If-None-Match": etag})
    assert res.status_code == 304
    assert res.content == b""

    res = client.get(f"/files/{fid}/pages/1.webp?w=320&v={sha[:12]}")
    assert "immutable" in res.headers["cache-control"]
    assert webp_size(res.content)[0] == 320
    assert client.get(f"/files/{fid}/pages/1.webp?v=stale").headers["cache-control"] == (
        "private, no-cache")

    assert client.get(f"/files/{fid}/pages/3.webp").status_code == 404
    assert client.get(f"/files/{fid}/pages/0.webp").status_code == 404
    assert client.get(f"/files/{fid}/pages/x.webp").status_code == 404
    assert client.get("/files/999/pages/1.webp").status_code == 404


def test_image_and_text_thumbnails(client, conn, config):
    pid = create_pattern(conn, config, "Ella", files={"foto.jpg": pdfs.jpeg_bytes((800, 600)),
                                                      "a.txt": pdfs.utf8_text()})
    image = file_id(conn, pid, name="foto.jpg")
    res = client.get(f"/files/{image}/pages/1.webp?w=320")
    assert res.status_code == 200
    assert webp_size(res.content) == (320, 240)
    assert client.get(f"/files/{image}/pages/2.webp").status_code == 404
    assert client.get(f"/files/{file_id(conn, pid, name='a.txt')}/pages/1.webp").status_code == 404


# --- covers -------------------------------------------------------------------------------------


def test_cover(client, conn, config):
    pid = create_pattern(conn, config, "Ella", cover="c.jpg",
                         files={"c.jpg": pdfs.jpeg_bytes((900, 1200)), "a.pdf": pdfs.a4_pdf()})
    sha = files_model.get_cover(conn, pid)["sha256"]

    full = client.get(f"/patterns/{pid}/cover.webp")
    assert full.status_code == 200
    assert webp_size(full.content) == (900, 1200)

    small = client.get(f"/patterns/{pid}/cover.webp?w=640&v={sha[:12]}")
    assert small.status_code == 200
    assert webp_size(small.content) == (640, 853)
    assert "immutable" in small.headers["cache-control"]
    res = client.get(f"/patterns/{pid}/cover.webp?w=640",
                     headers={"If-None-Match": small.headers["etag"]})
    assert res.status_code == 304


def test_cover_placeholder(client, conn, config):
    pid = create_pattern(conn, config, "Bez náhledu")
    res = client.get(f"/patterns/{pid}/cover.webp?w=640", follow_redirects=False)
    assert res.status_code == 302
    assert res.headers["location"] == "/static/img/cover-placeholder.svg"
    res = client.get(f"/patterns/{pid}/cover.webp")
    assert res.status_code == 200
    assert res.headers["content-type"].startswith("image/svg+xml")
    assert client.get("/patterns/999/cover.webp").status_code == 404


def test_cover_from_a_pdf_and_from_an_unreadable_file(client, conn, config):
    pid = create_pattern(conn, config, "Ella", cover="a.pdf", files={"a.pdf": pdfs.a4_pdf()})
    res = client.get(f"/patterns/{pid}/cover.webp?w=320", follow_redirects=False)
    assert res.status_code == 200 and webp_size(res.content)[0] == 320
    row = files_model.get_cover(conn, pid)
    files_model.file_abspath(config, row).write_bytes(b"broken")
    res = client.get(f"/patterns/{pid}/cover.webp?w=640", follow_redirects=False)
    assert res.status_code == 302  # the placeholder


def test_cover_of_trashed_pattern(client, conn, config):
    pid = create_pattern(conn, config, "Ella", cover="c.png", files={"c.png": pdfs.png_bytes()})
    patterns.trash(conn, pid)
    res = client.get(f"/patterns/{pid}/cover.webp?w=160", follow_redirects=False)
    assert res.status_code == 200
