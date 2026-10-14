import io
import re
from urllib.parse import quote

import pytest
from PIL import Image

from robeward import sizes, storage
from robeward.models import files, patterns
from tests.pdfs import A0, A4, pdf_bytes


def upload(client, tmp_path, name="Ella_Dress_Instructions.pdf", data=None, **kw):
    data = data if data is not None else pdf_bytes(tmp_path, name, **kw)
    r = client.post("/uploads", files={"file": (name, data, "application/pdf")})
    assert r.status_code == 200, r.text
    return r.json()["files"][0]


def eu_ids(conn):
    eu = next(s for s in sizes.list_systems(conn) if s["slug"] == "eu_women")
    return {s["label"]: s["id"] for s in eu["sizes"]}


def mtype(conn, slug):
    return next(m["id"] for m in sizes.list_measurement_types(conn) if m["slug"] == slug)


def create(client, tmp_path, conn, **extra):
    up = upload(client, tmp_path)
    key = up["key"]
    eu = eu_ids(conn)
    data = {"name": "Ella", "designer": "Named", "difficulty": "3",
            "tags_garment_type": ["id:1", "new:Gown"], "tags_audience": ["new:women"],
            "size": [str(eu["36"]), str(eu["38"])],
            f"chart-{eu['36']}-{mtype(conn, 'bust')}": "84,5",
            "file_key": [key], f"file_role:{key}": "instructions",
            f"file_label:{key}": "Booklet", "cover_source": "auto",
            "price": "12,50", "currency": "eur", "notes": "**Bold** <b>x</b>",
            "source_url": "https://example.com/ella"}
    data.update(extra)
    r = client.post("/patterns", data=data, follow_redirects=False)
    assert r.status_code == 303, r.text
    return int(r.headers["location"].rsplit("/", 1)[1]), up


def test_upload_response(client, tmp_path):
    up = upload(client, tmp_path, "Coat_A0.pdf", size_mm=A0, pages=2)
    assert up["page_count"] == 2 and up["paper_size"] == "A0"
    assert up["role"] == "copyshop" and up["suggested_name"] == "Coat"
    assert up["duplicates"] == []


def test_upload_rejects_non_pdf(client):
    r = client.post("/uploads", files={"file": ("x.pdf", b"not a pdf", "application/pdf")})
    assert r.status_code == 422
    assert r.json()["errors"][0]["filename"] == "x.pdf"


def test_upload_too_large(client, config, tmp_path):
    config.max_upload_mb = 1
    big = pdf_bytes(tmp_path) + b"%" * (1024 * 1024)
    r = client.post("/uploads", files={"file": ("x.pdf", big, "application/pdf")})
    assert r.status_code == 422 and "larger" in r.json()["errors"][0]["error"]
    assert list(config.staging_path.iterdir()) == []
    # A request far over the limit is refused before parsing.
    config.max_upload_mb = 0
    r = client.post("/uploads", files={"file": ("x.pdf", big, "application/pdf")})
    assert r.status_code == 413


def _chunked_multipart(field, filename, data):
    boundary = "rwboundary"
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{field}\"; "
            f"filename=\"{filename}\"\r\nContent-Type: application/octet-stream\r\n\r\n"
            ).encode() + data + f"\r\n--{boundary}--\r\n".encode()

    def chunks():  # a generator body is sent chunked, without Content-Length
        for i in range(0, len(body), 65536):
            yield body[i:i + 65536]

    return chunks(), {"content-type": f"multipart/form-data; boundary={boundary}"}


def test_body_limit_enforced_while_streaming(client, config, tmp_path, monkeypatch):
    from robeward.web.routes import files as files_routes

    monkeypatch.setattr(files_routes, "MAX_FILES_PER_UPLOAD", 1)
    config.max_upload_mb = 1
    big = pdf_bytes(tmp_path) + b"\0" * (2 * 1024 * 1024)
    content, headers = _chunked_multipart("file", "a.pdf", big)
    assert client.post("/uploads", content=content, headers=headers).status_code == 413
    content, headers = _chunked_multipart("cover_image", "c.png", big)
    assert client.post("/patterns", content=content, headers=headers).status_code == 413
    assert not any(config.staging_path.iterdir())


def test_add_pattern_and_detail(client, conn, config, tmp_path):
    pid, up = create(client, tmp_path, conn)
    row = patterns.get_pattern(conn, pid)
    assert row["name"] == "Ella" and row["currency"] == "EUR" and float(row["price"]) == 12.5
    r = client.get(f"/patterns/{pid}")
    assert r.status_code == 200
    html = r.text
    for text in ("Ella", "Named", "Dress", "Gown", "Women", "EU women 36, 38", "84.5",
                 "Booklet", "Instructions", "1 page · A4", "<strong>Bold</strong>",
                 "&lt;b&gt;x&lt;/b&gt;", 'rel="noreferrer noopener"', "€12.50"):
        assert text in html, text
    fid = files.list_files(conn, pid)[0]["id"]
    assert 'class="small js-project primary"' not in html  # instructions aren't highlighted
    assert f'data-file-id="{fid}"' in html and f'/files/{fid}/preview' in html
    # The duplicate is reported on a second upload of the same bytes.
    stored = storage.library_file(config, files.list_files(conn, pid)[0]["stored_path"])
    again = upload(client, tmp_path, data=stored.read_bytes())
    assert again["duplicates"][0]["pattern_id"] == pid
    # One library card: cover and title link.
    assert client.get("/").text.count(f'href="/patterns/{pid}"') == 2


def test_validation_errors_keep_input(client, conn, tmp_path):
    up = upload(client, tmp_path)
    key = up["key"]
    r = client.post("/patterns", data={
        "name": "", "fabric_width_cm": "abc", "difficulty": "9", "source_url": "javascript:x",
        "purchase_date": "2024-13-01", "currency": "XXXX", "tags_general": ["new:Keep me"],
        "file_key": [key], f"file_label:{key}": "kept label", "notes": "my notes"})
    assert r.status_code == 422
    for field in ("name", "fabric_width_cm", "difficulty", "source_url", "purchase_date",
                  "currency"):
        assert f'id="err-{field}"' in r.text, field
    assert "my notes" in r.text and "kept label" in r.text and "Keep me" in r.text
    assert conn.execute("SELECT count(*) FROM patterns").fetchone()[0] == 0
    assert storage.staging_dir(client.app.state.config, up["upload_id"]).is_dir()


def test_invalid_chart_value(client, conn, tmp_path):
    eu = eu_ids(conn)
    cell = f"chart-{eu['36']}-{mtype(conn, 'bust')}"
    r = client.post("/patterns", data={"name": "X", "size": [str(eu["36"])], cell: "-3"})
    assert r.status_code == 422 and 'id="err-chart"' in r.text
    assert f'"chart_errors": ["{cell[6:]}"]' in r.text
    # Values for unselected sizes are ignored, not errors.
    r = client.post("/patterns", data={"name": "X", cell: "abc"}, follow_redirects=False)
    assert r.status_code == 303


def test_edit_and_conflict(client, conn, tmp_path):
    pid, _ = create(client, tmp_path, conn)
    r = client.get(f"/patterns/{pid}/edit")
    assert r.status_code == 200
    stamp = re.search(r'name="updated_at" value="([^"]+)"', r.text)[1]
    fid = files.list_files(conn, pid)[0]["id"]
    key = f"file:{fid}"
    data = {"name": "Ella v2", "updated_at": stamp, "file_key": [key],
            f"file_role:{key}": "print", f"file_label:{key}": "", "cover_source": "auto",
            "tags_garment_type": ["id:1"]}
    r = client.post(f"/patterns/{pid}", data=data, follow_redirects=False)
    assert r.status_code == 303
    row = patterns.get_pattern(conn, pid)
    assert row["name"] == "Ella v2" and row["designer"] is None
    assert files.get_file(conn, fid)["role"] == "print"
    assert sizes.pattern_size_ids(conn, pid) == []  # sizes cleared → chart cleared
    assert sizes.get_chart(conn, pid) == {}
    # A second save with the old stamp conflicts and keeps the user's input.
    data["name"] = "Stale edit"
    r = client.post(f"/patterns/{pid}", data=data)
    assert r.status_code == 409 and "Stale edit" in r.text and "changed somewhere else" in r.text
    assert patterns.get_pattern(conn, pid)["name"] == "Ella v2"


def test_save_with_chart_column_deleted_meanwhile(client, conn, tmp_path):
    from robeward.models import vocab_admin

    pid, _ = create(client, tmp_path, conn)
    stamp = patterns.get_pattern(conn, pid)["updated_at"]
    custom = vocab_admin.create_entry(conn, "measurement_type", "Wrist")
    eu = eu_ids(conn)
    vocab_admin.delete_entry(conn, "measurement_type", custom)  # e.g. on another device
    r = client.post(f"/patterns/{pid}", data={
        "name": "Ella", "updated_at": stamp, "size": [str(eu["36"])],
        f"chart-{eu['36']}-{mtype(conn, 'bust')}": "84", f"chart-{eu['36']}-{custom}": "16"},
        follow_redirects=False)
    assert r.status_code == 303
    assert sizes.get_chart(conn, pid) == {(eu["36"], mtype(conn, "bust")): 84.0}


def test_remove_file_on_edit(client, conn, config, tmp_path):
    pid, _ = create(client, tmp_path, conn)
    row = files.list_files(conn, pid)[0]
    path = storage.library_file(config, row["stored_path"])
    client.get(f"/files/{row['id']}/pages/1.webp?w=160")
    stamp = patterns.get_pattern(conn, pid)["updated_at"]
    r = client.post(f"/patterns/{pid}", data={"name": "Ella", "updated_at": stamp,
                                              "remove_file": str(row["id"])},
                    follow_redirects=False)
    assert r.status_code == 303
    assert files.list_files(conn, pid) == [] and not path.exists()
    assert not storage.thumbs_dir(config, row["id"]).exists()


def test_favorite_toggle(client, conn, tmp_path):
    pid, _ = create(client, tmp_path, conn)
    r = client.post(f"/patterns/{pid}/favorite", headers={"HX-Request": "true"})
    assert r.status_code == 200 and "is-favorite" in r.text and "<html" not in r.text
    assert patterns.get_pattern(conn, pid)["is_favorite"] == 1
    r = client.post(f"/patterns/{pid}/favorite",
                    headers={"referer": "http://testserver/?q=x"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/?q=x"
    assert patterns.get_pattern(conn, pid)["is_favorite"] == 0
    r = client.post(f"/patterns/{pid}/favorite",
                    headers={"referer": "http://evil.example/"}, follow_redirects=False)
    assert r.headers["location"] == f"/patterns/{pid}"
    assert client.post("/patterns/999/favorite").status_code == 404


def test_delete_moves_to_trash(client, conn, tmp_path):
    pid, _ = create(client, tmp_path, conn)
    r = client.post(f"/patterns/{pid}/delete", follow_redirects=False)
    assert r.status_code == 303
    assert client.get(f"/patterns/{pid}").status_code == 404
    assert patterns.get_pattern(conn, pid, include_deleted=True)["deleted_at"]


def test_raw_file_range_and_disposition(client, conn, config, tmp_path):
    pid, _ = create(client, tmp_path, conn)
    row = files.list_files(conn, pid)[0]
    content = storage.library_file(config, row["stored_path"]).read_bytes()
    r = client.get(f"/files/{row['id']}/raw")
    assert r.status_code == 200 and r.content == content
    assert r.headers["content-type"] == "application/pdf"
    assert r.headers["content-disposition"].startswith("inline;")
    r = client.get(f"/files/{row['id']}/raw", headers={"Range": "bytes=0-4"})
    assert r.status_code == 206 and r.content == b"%PDF-"
    assert r.headers["content-range"] == f"bytes 0-4/{len(content)}"
    r = client.get(f"/files/{row['id']}/raw?download=1")
    assert r.headers["content-disposition"].startswith("attachment;")
    assert client.get("/files/999/raw").status_code == 404


def test_content_disposition_unicode():
    from robeward.web.routes.files import content_disposition

    value = content_disposition("attachment", 'Šaty "nové"\r\n.pdf')
    assert "\r" not in value and "\n" not in value
    assert 'filename="aty _nov_.pdf"' in value
    assert "filename*=UTF-8''" + quote('Šaty "nové".pdf', safe="") in value


def test_thumbnails(client, conn, config, tmp_path):
    up = upload(client, tmp_path, "multi.pdf", size_mm=A4, pages=3)
    r = client.post("/patterns", data={"name": "M", "file_key": [up["key"]]},
                    follow_redirects=False)
    pid = int(r.headers["location"].rsplit("/", 1)[1])
    fid = files.list_files(conn, pid)[0]["id"]
    r = client.get(f"/files/{fid}/pages/3.webp?w=200")
    assert r.status_code == 200 and r.headers["content-type"] == "image/webp"
    assert Image.open(io.BytesIO(r.content)).width == 320  # clamped up to an allowed width
    assert storage.thumb_path(config, fid, 3, 320).is_file()
    r = client.get(f"/files/{fid}/pages/1.webp?w=100000")
    assert Image.open(io.BytesIO(r.content)).width == 1280
    assert client.get(f"/files/{fid}/pages/4.webp").status_code == 404
    assert client.get(f"/files/{fid}/pages/0.webp").status_code == 404


@pytest.mark.parametrize("fmt", ["PNG", "JPEG"])
def test_cover_upload_and_auto(client, conn, config, tmp_path, fmt):
    pid, _ = create(client, tmp_path, conn)
    r = client.get(f"/patterns/{pid}/cover.webp")
    assert r.status_code == 200 and r.headers["content-type"] == "image/webp"  # auto cover
    buf = io.BytesIO()
    Image.new("RGB", (3000, 1500), "red").save(buf, format=fmt)
    stamp = patterns.get_pattern(conn, pid)["updated_at"]
    r = client.post(f"/patterns/{pid}", data={"name": "Ella", "updated_at": stamp,
                                              "cover_source": "upload"},
                    files={"cover_image": ("c.img", buf.getvalue(), "image/png")},
                    follow_redirects=False)
    assert r.status_code == 303, r.text
    path = storage.cover_path(config, pid)
    img = Image.open(path)
    assert img.format == "WEBP" and img.size == (1200, 600)
    assert patterns.get_pattern(conn, pid)["cover_source"] == "upload"
    assert client.get(f"/patterns/{pid}/cover.webp").content == path.read_bytes()
    # Back to automatic removes the uploaded image.
    stamp = patterns.get_pattern(conn, pid)["updated_at"]
    client.post(f"/patterns/{pid}", data={"name": "Ella", "updated_at": stamp,
                                          "cover_source": "auto"})
    assert not path.exists()


def test_cover_upload_invalid_and_placeholder(client, conn, tmp_path):
    r = client.post("/patterns", data={"name": "No files", "cover_source": "upload"},
                    files={"cover_image": ("c.png", b"not an image", "image/png")})
    assert r.status_code == 422 and 'id="err-cover_image"' in r.text
    r = client.post("/patterns", data={"name": "No files"}, follow_redirects=False)
    pid = int(r.headers["location"].rsplit("/", 1)[1])
    r = client.get(f"/patterns/{pid}/cover.webp")
    assert r.status_code == 200 and r.headers["content-type"].startswith("image/svg+xml")


def test_damaged_stored_pdf_degrades_gracefully(client, conn, config, tmp_path):
    pid, _ = create(client, tmp_path, conn)
    row = files.list_files(conn, pid)[0]
    storage.library_file(config, row["stored_path"]).write_bytes(b"%PDF-1.4 damaged")
    assert client.get(f"/files/{row['id']}/pages/1.webp").status_code == 404
    r = client.get(f"/patterns/{pid}/cover.webp")
    assert r.status_code == 200 and r.headers["content-type"].startswith("image/svg+xml")
    assert client.get(f"/patterns/{pid}").status_code == 200


def test_malformed_numbers_in_form_are_rejected_not_500(client, conn, tmp_path):
    huge = "9" * 30
    r = client.post("/patterns", data={"name": "x", "difficulty": "\u00b2"})
    assert r.status_code == 422 and 'id="err-difficulty"' in r.text
    r = client.post("/patterns", data={
        "name": "x", "size": [huge, "\u00b2"], "remove_file": huge,
        "tags_garment_type": [f"id:{huge}", "id:\u00b2"], "file_key": [f"file:{huge}"],
        f"chart-{huge}-{huge}": "80"}, follow_redirects=False)
    assert r.status_code == 303
    r = client.post("/import", json={"rows": [{"name": "x", "tags": {"general": [f"id:{huge}"]},
                                               "files": []}]})
    assert r.status_code == 200 and r.json()["results"][0]["field"] == "files"


def test_duplicates_one_per_pattern_and_marked_in_trash(client, conn, tmp_path):
    data = pdf_bytes(tmp_path, "same.pdf")
    keys = [upload(client, tmp_path, "same.pdf", data=data)["key"] for _ in range(2)]
    r = client.post("/patterns", data={"name": "Twice", "file_key": keys},
                    follow_redirects=False)
    pid = int(r.headers["location"].rsplit("/", 1)[1])
    assert upload(client, tmp_path, "same.pdf", data=data)["duplicates"] == [
        {"pattern_id": pid, "pattern_name": "Twice", "in_trash": False}]
    client.post(f"/patterns/{pid}/delete")
    assert upload(client, tmp_path, "same.pdf", data=data)["duplicates"] == [
        {"pattern_id": pid, "pattern_name": "Twice", "in_trash": True}]


def test_suggest(client, conn, tmp_path):
    create(client, tmp_path, conn)
    assert client.get("/suggest/designer?q=nam").json() == [{"name": "Named"}]
    names = [i["name"] for i in client.get("/suggest/garment_type?q=dr").json()]
    assert names == ["Dress"]
    assert "Gown" in [i["name"] for i in client.get("/suggest/garment_type?q=go").json()]
    assert client.get("/suggest/size_system?q=eu").json()[0]["name"].startswith("EU")
    assert client.get("/suggest/measurement_type?q=bu").json()[0]["name"] == "Bust"
    assert client.get("/suggest/nope").status_code == 404


def test_create_size_system_endpoint(client):
    r = client.post("/size-systems", data={"name": "Named Clothing", "sizes": "0, 2, 4"})
    assert r.status_code == 200
    body = r.json()
    assert body["name"] == "Named Clothing" and [s["label"] for s in body["sizes"]] == \
        ["0", "2", "4"]
    r = client.post("/size-systems", data={"name": "named clothing", "sizes": "1"})
    assert r.status_code == 422 and r.json()["field"] == "name"


def test_forms_render_and_about(client, conn, tmp_path):
    r = client.get("/patterns/new")
    assert r.status_code == 200
    assert 'id="pattern-form-data"' in r.text and 'x-data="patternForm"' in r.text
    assert 'inputmode="decimal"' in r.text
    # "no-referrer" would make browsers send `Origin: null` on form posts (CSRF-blocked).
    assert r.headers["referrer-policy"] == "same-origin"
    assert client.get("/patterns/999/edit").status_code == 404
    r = client.get("/about")
    assert r.status_code == 200 and "PDF.js" in r.text and "Alpine.js" in r.text
