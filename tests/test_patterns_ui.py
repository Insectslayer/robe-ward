import html
import io
import json
import re
import zipfile

from robeward.models import files as files_model
from robeward.models import patterns
from robeward.models import tags as tags_model
from tests import pdfs
from tests.helpers import create_pattern, sample_pattern, size_ids, stage, tag_ids

HTML = {"accept": "text/html"}
HTMX = {"hx-request": "true"}


def form_state(page) -> dict:
    """The JSON state of the patternForm component in a rendered form."""
    match = re.search(r"data-state='([^']*)'", page.text)
    assert match, "no data-state"
    return json.loads(html.unescape(match[1]))


def data_attr(page, name: str):
    match = re.search(rf"data-{name}='([^']*)'", page.text)
    assert match, name
    return json.loads(html.unescape(match[1]))


def tag_id(conn, kind, name):
    tag = tags_model.find_by_name(conn, kind, name)
    return tag["id"] if tag else None


def new_form_fields(conn, config, **extra):
    """A typical Add form: two PDFs, a JPEG in the cover slot, tags and sizes."""
    guide = stage(config, conn, pdfs.a4_pdf(pages=2), "Ella návod.pdf", "Ella/Ella návod.pdf")
    sheet = stage(config, conn, pdfs.a0_pdf(), "Ella A0.pdf", "Ella/Ella A0.pdf")
    photo = stage(config, conn, pdfs.jpeg_bytes((300, 400)), "cover.jpg", "Ella/cover.jpg")
    fields = {
        "name": "Ella",
        "tag": [str(tag_id(conn, "garment_type", "Šaty")), str(tag_id(conn, "fabric", "Úplet"))],
        "new_tag": ["general:léto", "audience:Babičky"],
        "size": [str(i) for i in size_ids(conn, {"EU": ["36", "38"], "Mezinárodní": ["S"]})],
        "new_file": [guide.id, sheet.id, photo.id],
        f"new_kind_{guide.id}": "instructions",
        f"new_label_{guide.id}": "Návod A4",
        f"new_kind_{sheet.id}": "pattern",
        f"new_label_{sheet.id}": "",
        "cover": f"staged:{photo.id}",
        "cover_touched": "1",
        "fabric_notes": "2,4 m při šířce 140 cm",
        "hardware": "skrytý zip",
        "notes": "Pozor na **délku**",
        "is_made": "1",
    }
    fields.update(extra)
    return fields, (guide, sheet, photo)


# --- Add ----------------------------------------------------------------------------------------


def test_add_form_renders(client):
    page = client.get("/patterns/new", headers=HTML)
    assert page.status_code == 200
    assert 'x-data="patternForm"' in page.text and 'action="/patterns"' in page.text
    for legend in ("Základní údaje", "Typ oděvu a pro koho", "Velikosti", "Materiály", "Stav",
                   "Poznámky", "Soubory", "Bez náhledu"):
        assert legend in page.text
    assert "/static/js/pattern_form.js" in page.text
    assert 'name="updated_at"' not in page.text
    state = form_state(page)
    assert state["mode"] == "new" and state["cover"] == "none" and state["files"] == []
    systems = data_attr(page, "systems")
    assert "EU" in [s["kind"] for s in systems]
    assert " style=" not in page.text and "<script>" not in page.text


def test_create_with_files_tags_sizes_and_cover(client, conn, config):
    fields, (guide, sheet, photo) = new_form_fields(conn, config)
    resp = client.post("/patterns", data=fields, follow_redirects=False)
    assert resp.status_code == 303, resp.text
    pid = int(resp.headers["location"].rsplit("/", 1)[1])
    assert resp.cookies.get("rw_flash") == "created"

    info = patterns.detail(conn, pid)
    assert info["pattern"]["name"] == "Ella" and info["pattern"]["is_made"] == 1
    assert info["pattern"]["notes"] == "Pozor na **délku**"
    assert [t["name"] for t in info["tags"]["garment_type"]] == ["Šaty"]
    assert [t["name"] for t in info["tags"]["general"]] == ["léto"]  # created on save
    assert [t["name"] for t in info["tags"]["audience"]] == ["Babičky"]
    assert info["size_summary"] == "EU 36–38, S"
    files = {f["original_filename"]: f for f in info["files"]}
    assert files["Ella návod.pdf"]["kind"] == "instructions"
    assert files["Ella návod.pdf"]["label"] == "Návod A4"
    assert files["Ella A0.pdf"]["kind"] == "pattern"
    assert files["cover.jpg"]["kind"] == "other"  # the cover is a file like the others
    assert info["cover"]["original_filename"] == "cover.jpg"
    assert len(info["files"]) == 3

    page = client.get(f"/patterns/{pid}", headers=HTML)
    assert "Střih byl uložen." in page.text


def test_create_cover_from_uploaded_file(client, conn, config):
    fields, (guide, sheet, photo) = new_form_fields(conn, config)
    fields["cover"] = f"staged:{guide.id}"
    resp = client.post("/patterns", data=fields, follow_redirects=False)
    assert resp.status_code == 303
    pid = int(resp.headers["location"].rsplit("/", 1)[1])
    info = patterns.detail(conn, pid)
    assert info["cover"]["original_filename"] == "Ella návod.pdf"
    assert len(info["files"]) == 3


def test_create_without_cover(client, conn, config):
    fields, _ = new_form_fields(conn, config, cover="none")
    resp = client.post("/patterns", data=fields, follow_redirects=False)
    pid = int(resp.headers["location"].rsplit("/", 1)[1])
    assert patterns.detail(conn, pid)["cover"] is None


def test_validation_error_keeps_everything(client, conn, config):
    fields, (guide, sheet, photo) = new_form_fields(conn, config, name="   ")
    before = conn.execute("SELECT count(*) FROM tags").fetchone()[0]
    resp = client.post("/patterns", data=fields)
    assert resp.status_code == 422
    assert "Vyplňte název." in resp.text
    assert conn.execute("SELECT count(*) FROM patterns").fetchone()[0] == 0
    # The inline-created tags were rolled back with the failed save ...
    assert conn.execute("SELECT count(*) FROM tags").fetchone()[0] == before
    # ... but are still in the form, like everything else.
    general = data_attr(resp, "tags")
    assert general == [{"id": None, "name": "léto", "color": None}]
    assert "Babičky" in resp.text and "Šaty" in resp.text
    assert set(data_attr(resp, "selected")) == {int(i) for i in fields["size"]}
    state = form_state(resp)
    assert [f["id"] for f in state["files"]] == [guide.id, sheet.id, photo.id]
    assert state["files"][0]["label"] == "Návod A4"
    assert state["files"][0]["kind"] == "instructions"
    assert state["cover"] == f"staged:{photo.id}" and state["coverTouched"] is True
    assert "2,4 m při šířce 140 cm" in resp.text and "Pozor na **délku**" in resp.text
    assert "skrytý zip" in resp.text


def test_file_kind_error_is_shown_on_the_row(client, conn, config):
    fields, (guide, sheet, photo) = new_form_fields(conn, config)
    png = stage(config, conn, pdfs.png_bytes(), "foto.png")
    fields["new_file"] = [*fields["new_file"], png.id]
    fields[f"new_kind_{png.id}"] = "pattern"  # patterns must be PDFs
    resp = client.post("/patterns", data=fields)
    assert resp.status_code == 422
    row = next(f for f in form_state(resp)["files"] if f["id"] == png.id)
    assert "nelze uložit jako" in row["error"]
    assert "nelze uložit jako" in resp.text  # also in the summary at the top


def test_expired_uploads(client, conn, config):
    fields, (guide, sheet, photo) = new_form_fields(conn, config)
    fields["new_file"] = [guide.id, "0" * 32]
    resp = client.post("/patterns", data=fields)
    assert resp.status_code == 422
    assert "Nahrajte je prosím znovu" in resp.text
    state = form_state(resp)
    assert [f["id"] for f in state["files"]] == [guide.id]


def test_expired_cover_empties_the_slot(client, conn, config):
    fields, (guide, _, _) = new_form_fields(conn, config)
    fields.update({"new_file": [guide.id, "0" * 32], "cover": "staged:" + "0" * 32})
    resp = client.post("/patterns", data=fields)
    assert resp.status_code == 422 and form_state(resp)["cover"] == "none"


def test_cover_outside_the_files_is_refused(client, conn, config):
    fields, (guide, _, photo) = new_form_fields(conn, config)
    fields["new_file"] = [guide.id]
    resp = client.post("/patterns", data=fields)
    assert resp.status_code == 422
    assert "Náhledem může být jen některý ze souborů střihu." in resp.text


def test_staged_thumbnail(client, conn, config):
    _, (guide, _, photo) = new_form_fields(conn, config)
    text = stage(config, conn, pdfs.utf8_text(), "poznámky.txt")
    for item in (guide, photo):
        res = client.get(f"/uploads/{item.id}/thumb.webp?w=160")
        assert res.status_code == 200 and res.headers["content-type"] == "image/webp"
        assert res.content[8:12] == b"WEBP"
    for staged_id in (text.id, "0" * 32, "..%2F..%2Fx"):
        assert client.get(f"/uploads/{staged_id}/thumb.webp").status_code == 404


def test_invalid_new_tag_name(client, conn, config):
    fields, _ = new_form_fields(conn, config, new_tag=["general:" + "x" * 150])
    resp = client.post("/patterns", data=fields)
    assert resp.status_code == 422
    assert "nejvýše 100 znaků" in resp.text


# --- Edit ---------------------------------------------------------------------------------------


def test_edit_form_prefilled(client, conn, config):
    pid = sample_pattern(conn, config)
    row = patterns.get(conn, pid)
    page = client.get(f"/patterns/{pid}/edit", headers=HTML)
    assert page.status_code == 200
    assert f'value="{row["updated_at"]}"' in page.text
    assert 'value="Ella"' in page.text
    state = form_state(page)
    assert state["mode"] == "edit" and not any(f["is_new"] for f in state["files"])
    names = sorted(f["name"] for f in state["files"])
    assert names == ["Ella A0.pdf", "Ella návod.pdf", "cover.jpg", "hotovo.png"]
    assert state["cover"] == f"file:{files_model.get_cover(conn, pid)['id']}"
    png = next(f for f in state["files"] if f["name"] == "hotovo.png")
    assert png["accepted_kinds"] == ["instructions", "other"] and png["can_be_cover"]
    assert [t["name"] for t in data_attr(page, "tags")] == []  # general tags
    assert "Šaty" in page.text and "skrytý zip 40 cm" in page.text
    assert client.get("/patterns/999/edit", headers=HTML).status_code == 404


def _edit_fields(conn, pid, **extra):
    """The Edit form as it would be posted unchanged."""
    data = patterns.input_for(conn, pid)
    files = patterns.detail(conn, pid)["files"]
    fields = {
        "name": data.name,
        "updated_at": patterns.get(conn, pid)["updated_at"],
        "tag": [str(i) for i in data.all_tag_ids()],
        "size": [str(i) for i in data.size_ids],
        "fabric_notes": data.fabric_notes or "",
        "hardware": data.hardware or "",
        "notes": data.notes or "",
        "file_id": [str(f["id"]) for f in files],
        "cover": "keep",
    }
    for f in files:
        fields[f"file_kind_{f['id']}"] = f["kind"]
        fields[f"file_label_{f['id']}"] = f["label"] or ""
    fields.update(extra)
    return fields


def _files_by_name(conn, pid):
    return {f["original_filename"]: f for f in patterns.detail(conn, pid)["files"]}


def test_edit_files_replace_remove_kind_and_cover(client, conn, config):
    pid = sample_pattern(conn, config)
    before = _files_by_name(conn, pid)
    guide, sheet, png = before["Ella návod.pdf"], before["Ella A0.pdf"], before["hotovo.png"]
    replacement = stage(config, conn, pdfs.a0_pdf(pages=2), "Ella A0 v2.pdf")
    extra_file = stage(config, conn, pdfs.utf8_text(), "poznámky.txt")
    fields = _edit_fields(conn, pid, **{
        "name": "Ella 2",
        "file_remove": [str(guide["id"])],
        f"file_replace_{sheet['id']}": replacement.id,
        f"file_label_{sheet['id']}": "A0 opravené",
        f"file_kind_{png['id']}": "instructions",
        "new_file": [extra_file.id],
        f"new_kind_{extra_file.id}": "other",
        "cover": f"file:{png['id']}",
        "is_favorite": "1",
    })
    resp = client.post(f"/patterns/{pid}", data=fields, follow_redirects=False)
    assert resp.status_code == 303, resp.text
    assert resp.headers["location"] == f"/patterns/{pid}"
    assert resp.cookies.get("rw_flash") == "saved"

    after = _files_by_name(conn, pid)
    assert "Ella návod.pdf" not in after
    assert not (config.library_dir / guide["stored_path"]).exists()
    new_sheet = after["Ella A0 v2.pdf"]
    assert new_sheet["id"] == sheet["id"] and new_sheet["page_count"] == 2
    assert new_sheet["label"] == "A0 opravené" and new_sheet["kind"] == "pattern"
    assert after["hotovo.png"]["kind"] == "instructions"
    assert after["poznámky.txt"]["kind"] == "other"
    cover = patterns.detail(conn, pid)["cover"]
    assert cover["original_filename"] == "hotovo.png"
    row = patterns.get(conn, pid)
    assert row["name"] == "Ella 2" and row["is_favorite"] == 1


def test_edit_remove_cover_and_tags(client, conn, config):
    pid = sample_pattern(conn, config)
    fields = _edit_fields(conn, pid, cover="none", tag=[], size=[],
                          new_tag=["garment_type:Župan"])
    assert client.post(f"/patterns/{pid}", data=fields, follow_redirects=False).status_code == 303
    info = patterns.detail(conn, pid)
    assert info["cover"] is None
    assert [t["name"] for t in info["tags"]["garment_type"]] == ["Župan"]
    assert info["tags"]["audience"] == [] and info["sizes"] == []


def test_edit_validation_error_keeps_file_changes(client, conn, config):
    pid = sample_pattern(conn, config)
    files = _files_by_name(conn, pid)
    sheet, png = files["Ella A0.pdf"], files["hotovo.png"]
    replacement = stage(config, conn, pdfs.a0_pdf(pages=2), "Ella A0 v2.pdf")
    fields = _edit_fields(conn, pid, **{
        "name": "",
        "file_remove": [str(png["id"])],
        f"file_replace_{sheet['id']}": replacement.id,
        f"file_label_{sheet['id']}": "nový popisek",
    })
    resp = client.post(f"/patterns/{pid}", data=fields)
    assert resp.status_code == 422 and "Vyplňte název." in resp.text
    rows = {f["id"]: f for f in form_state(resp)["files"]}
    assert rows[png["id"]]["remove"] is True
    assert rows[sheet["id"]]["replace"]["id"] == replacement.id
    assert rows[sheet["id"]]["label"] == "nový popisek"
    assert _files_by_name(conn, pid)["Ella A0.pdf"]["label"] is None  # nothing saved


def test_edit_conflict_keeps_input(client, conn, config):
    pid = sample_pattern(conn, config)
    fields = _edit_fields(conn, pid, name="Moje verze")
    patterns.set_notes(conn, pid, "z tabletu", None)  # someone else saves meanwhile
    resp = client.post(f"/patterns/{pid}", data=fields)
    assert resp.status_code == 409
    assert "Střih se mezitím změnil" in resp.text
    assert 'value="Moje verze"' in resp.text
    assert 'name="overwrite"' not in resp.text
    assert patterns.get(conn, pid)["name"] == "Ella"


def test_edit_trashed_or_missing_pattern(client, conn, config):
    pid = create_pattern(conn, config, "Ella")
    patterns.trash(conn, pid)
    assert client.post(f"/patterns/{pid}", data={"name": "x"}).status_code == 404
    assert client.post("/patterns/999", data={"name": "x"}).status_code == 404


# --- detail -------------------------------------------------------------------------------------


def test_detail_page(client, conn, config):
    pid = sample_pattern(conn, config)
    conn.execute("UPDATE tags SET color_id = (SELECT id FROM colors WHERE slug = 'blue') "
                 "WHERE name = 'Šaty'")
    page = client.get(f"/patterns/{pid}", headers=HTML)
    assert page.status_code == 200
    text = page.text
    assert "<h1>Ella</h1>" in text
    assert '<span class="chip color--blue">Šaty</span>' in text
    assert "Ženy" in text and "Úplet" in text
    assert "<dt>EU</dt>" in text and "<dt>Mezinárodní</dt>" in text  # sizes only in the side column
    assert "2,4 m při šířce 140 cm" in text and "skrytý zip 40 cm" in text
    assert f"/patterns/{pid}/cover.webp?w=640" in text
    assert f'action="/patterns/{pid}/favorite"' in text and "★ Oblíbený" not in text
    assert f'href="/patterns/{pid}/edit"' in text
    assert f'href="/patterns/{pid}/files.zip"' in text
    assert f'action="/patterns/{pid}/delete"' in text
    files = _files_by_name(conn, pid)
    sheet, guide = files["Ella A0.pdf"], files["Ella návod.pdf"]
    assert f'/files/{sheet["id"]}/preview' in text
    assert f'/files/{sheet["id"]}/raw?download=1' in text
    # Projecting: every PDF, highlighted for pattern files; not for images.
    assert (f'class="button small primary" href="/projector/cs/calibrate?file={sheet["id"]}"'
            in text)
    assert f'class="button small" href="/projector/cs/calibrate?file={guide["id"]}"' in text
    assert f'calibrate?file={files["hotovo.png"]["id"]}' not in text
    # The cover is in the list like any other file, with a badge.
    assert text.count('<span class="badge">náhled</span>') == 1
    assert f'/files/{files["cover.jpg"]["id"]}/raw' in text
    assert "4\xa0soubory" in text
    assert client.get("/patterns/999", headers=HTML).status_code == 404


def test_detail_favorite_from_the_menu(client, conn, config):
    pid = sample_pattern(conn, config)
    url = f"/patterns/{pid}"
    assert "Přidat do oblíbených" in client.get(url, headers=HTML).text
    page = client.post(f"{url}/favorite", headers=HTML)  # plain form: redirected back
    assert page.url.path == url
    assert "★ Oblíbený" in page.text and "Odebrat z oblíbených" in page.text


def test_detail_files_sort(client, conn, config):
    pid = sample_pattern(conn, config)

    def order(sort):
        text = client.get(f"/patterns/{pid}?sort={sort}", headers=HTML).text
        return re.findall(r'<a class="file-name" href="/files/\d+/preview">([^<]+)</a>', text)

    assert order("kind") == ["Ella návod.pdf", "Ella A0.pdf", "cover.jpg", "hotovo.png"]
    assert order("name") == ["cover.jpg", "Ella A0.pdf", "Ella návod.pdf", "hotovo.png"]
    assert order("bogus") == order("kind")
    by_kind = client.get(f"/patterns/{pid}", headers=HTML).text
    assert re.findall(r'<li class="file-group"><h3>([^<]+)</h3>', by_kind) == [
        "Návod", "Střih", "Ostatní"]


def test_quick_notes(client, conn, config):
    pid = sample_pattern(conn, config)
    stamp = patterns.get(conn, pid)["updated_at"]
    form = client.get(f"/patterns/{pid}/notes", headers=HTMX)
    assert form.status_code == 200
    assert 'id="notes-panel"' in form.text and "<html" not in form.text
    assert 'x-data="mdEditor"' in form.text and f'value="{stamp}"' in form.text
    resp = client.post(f"/patterns/{pid}/notes", headers=HTMX,
                       data={"notes": "prodloužit o **3 cm**", "updated_at": stamp})
    assert resp.status_code == 200
    assert "<strong>3 cm</strong>" in resp.text and "Upravit poznámky" in resp.text
    assert patterns.get(conn, pid)["notes"] == "prodloužit o **3 cm**"
    cancel = client.get(f"/patterns/{pid}/notes?view=1", headers=HTMX)
    assert "<strong>3 cm</strong>" in cancel.text and "<form" not in cancel.text


def test_quick_notes_conflict_keeps_text(client, conn, config):
    pid = sample_pattern(conn, config)
    stale = patterns.get(conn, pid)["updated_at"]
    patterns.set_notes(conn, pid, "z tabletu", None)
    resp = client.post(f"/patterns/{pid}/notes", headers=HTMX,
                       data={"notes": "můj text", "updated_at": stale})
    assert resp.status_code == 200  # htmx swaps only 2xx; the conflict is in the partial
    assert "Střih se mezitím změnil" in resp.text and "můj text" in resp.text
    assert f'value="{stale}"' in resp.text
    assert patterns.get(conn, pid)["notes"] == "z tabletu"


def test_quick_notes_without_htmx(client, conn, config):
    pid = sample_pattern(conn, config)
    page = client.get(f"/patterns/{pid}/notes", headers=HTML)
    assert page.status_code == 200 and "<html" in page.text
    stamp = patterns.get(conn, pid)["updated_at"]
    resp = client.post(f"/patterns/{pid}/notes", data={"notes": "x", "updated_at": stamp},
                       follow_redirects=False)
    assert resp.status_code == 303 and resp.headers["location"] == f"/patterns/{pid}"
    resp = client.post(f"/patterns/{pid}/notes", data={"notes": "y", "updated_at": stamp})
    assert resp.status_code == 409 and "<html" in resp.text and ">y</textarea>" in resp.text


def test_zip_download(client, conn, config):
    pid = sample_pattern(conn, config, "Šaty Ella")
    resp = client.get(f"/patterns/{pid}/files.zip")
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "application/zip"
    disposition = resp.headers["content-disposition"]
    assert disposition.startswith('attachment; filename="Saty Ella.zip"')
    assert "filename*=UTF-8''%C5%A0aty%20Ella.zip" in disposition
    with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
        assert sorted(zf.namelist()) == sorted(
            ["Šaty Ella návod.pdf", "Šaty Ella A0.pdf", "hotovo.png", "cover.jpg"])
    assert client.get("/patterns/999/files.zip").status_code == 404


def test_pages_have_no_inline_scripts_or_styles(client, conn, config):
    pid = sample_pattern(conn, config)
    for url in ("/patterns/new", f"/patterns/{pid}", f"/patterns/{pid}/edit", "/trash",
                f"/patterns/{pid}/notes"):
        text = client.get(url, headers=HTML).text
        assert " style=" not in text and "hx-on" not in text, url
        assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", text), url
        assert not re.search(r'(src|href)="(https?:)?//', text), url


def test_tag_ids_helper_still_usable(conn, config):
    # Inline tags created through the form use the same find_or_create as the helpers.
    assert tag_ids(conn, {"general": ["léto"]}) == tag_ids(conn, {"general": ["Leto"]})
