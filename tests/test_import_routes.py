"""Bulk-import endpoints (SPEC §6.5, §8): GET /import, POST /import/proposal, POST /import."""

import shutil

from robeward import covers
from tests import pdfs
from tests.helpers import create_pattern


def upload(client, data, name, rel_path):
    resp = client.post("/uploads", files={"file": (name, data)}, data={"rel_path": rel_path})
    return resp


def propose(client, files, state=None, switch=None):
    resp = client.post("/import/proposal", json={"files": files, "state": state or {},
                                                  "switch": switch})
    assert resp.status_code == 200, resp.text
    return resp.json()


def rows(data):
    return {i["key"]: i for i in data["items"] if i["type"] == "row"}


def test_page_renders(client, conn):
    resp = client.get("/import")
    assert resp.status_code == 200
    html = resp.text
    assert 'x-data="bulkImport"' in html and "/static/js/import.js" in html
    assert "webkitdirectory" in html and "Výchozí hodnoty pro všechny řádky" in html
    assert "Jeden střih" in html and "Rozdělit podle složek" in html
    assert '<option value="Šaty">' in html  # tag suggestions
    assert "style=" not in html and "hx-on" not in html
    assert client.get("/static/js/import.js").status_code == 200
    assert client.get("/static/css/import.css").status_code == 200


def test_proposal_from_paths(client):
    files = [{"path": p, "size": 10} for p in (
        "Střihy/Named/Ella/Ella_navod.pdf", "Střihy/Named/Ella/A0/Ella_A0.pdf",
        "Střihy/Named/Kalle/Kalle.pdf", "Střihy/.DS_Store", "Střihy/x.exe", "Kalle.zip")]
    data = propose(client, files)
    assert data["upload"] == ["Střihy/Named/Ella/Ella_navod.pdf",
                              "Střihy/Named/Ella/A0/Ella_A0.pdf", "Střihy/Named/Kalle/Kalle.pdf",
                              "Kalle.zip"]
    assert {s["path"] for s in data["skipped"]} == {"Střihy/.DS_Store", "Střihy/x.exe"}
    kinds = [(i["type"], i.get("path") or i["key"]) for i in data["items"]]
    assert kinds == [("row", "Kalle.zip"), ("node", "Střihy"), ("node", "Střihy/Named"),
                     ("row", "Střihy/Named/Ella"), ("row", "Střihy/Named/Kalle")]
    ella = rows(data)["Střihy/Named/Ella"]
    assert ella["status"] == "pending" and ella["switch"]["mode"] == "single"
    assert [f["kind"] for f in ella["files"]] == ["instructions", "pattern"]
    assert rows(data)["Kalle.zip"]["files"][0]["placeholder"] is True
    assert data["counts"] == {"pending": 3, "ready": 0, "excluded": 0, "done": 0}


def test_full_flow_upload_switch_commit(client):
    paths = {"Ella/navod.pdf": pdfs.a4_pdf(), "Ella/A0/strih.pdf": pdfs.a0_pdf(),
             "Ella/cover.jpg": pdfs.jpeg_bytes()}
    files = [{"path": p, "size": len(d)} for p, d in paths.items()]
    zip_data = pdfs.zip_bytes({"A0/a.pdf": pdfs.a0_pdf(), "A4/b.pdf": pdfs.a4_pdf()})
    files.append({"path": "Kalle.zip", "size": len(zip_data)})
    data = propose(client, files)
    for f in files:
        content = zip_data if f["path"] == "Kalle.zip" else paths[f["path"]]
        resp = upload(client, content, f["path"].rsplit("/", 1)[-1], f["path"])
        assert resp.status_code == 200
        f["upload_id"] = resp.json()["upload_id"]
    data = propose(client, files)
    assert data["upload"] == []
    # The root Ella starts split; the archive's contents are guessed split (A0 + A4).
    assert set(rows(data)) == {"Ella/A0", "Ella/cover.jpg", "Ella/navod.pdf",
                               "Kalle.zip/A0", "Kalle.zip/A4"}
    state = {"split_out": ["x"], "merges": [{"into": "Ella/A0", "rows": ["Ella/navod.pdf"]}],
             "rows": {"Ella": {"name": "Ella šaty"}},
             "defaults": {"audience": ["Ženy"]}}
    data = propose(client, files, state, switch={"path": "Ella", "mode": "single"})
    assert data["cleared"] == 1 and data["state"]["merges"] == []
    assert data["state"]["modes"] == {"Ella": "single"}
    state = data["state"]
    data = propose(client, files, state, switch={"path": "Kalle.zip"})
    state = data["state"]
    assert state["modes"]["Kalle.zip"] == "single"
    found = rows(data)
    ella, kalle = found["Ella"], found["Kalle.zip"]
    assert ella["name"] == "Ella šaty" and ella["status"] == "ready"
    assert ella["cover"] == "Ella/cover.jpg" and ella["tags"]["audience"] == ["Ženy"]
    assert kalle["name"] == "Kalle" and len(kalle["files"]) == 2
    # Commit Ella with cover.jpg as "jen náhled".
    state["files"] = {"Ella/cover.jpg": {"import": False}}
    ella = rows(propose(client, files, state))["Ella"]
    assert ella["cover_only"] is True and len(ella["commit"]["files"]) == 2
    resp = client.post("/import", json=ella["commit"])
    assert resp.status_code == 200, resp.text
    result = resp.json()
    assert result["status"] == "imported" and result["url"] == f"/patterns/{result['pattern_id']}"
    assert result["key"] == "Ella" and result["warning"] is None
    # A retried commit doesn't create a second pattern.
    again = client.post("/import", json=ella["commit"]).json()
    assert again["status"] == "already_imported" and again["pattern_id"] == result["pattern_id"]
    data = propose(client, files, state)
    assert rows(data)["Ella"]["status"] == "done"
    assert rows(data)["Ella"]["pattern_id"] == result["pattern_id"]
    resp = client.post("/import", json=rows(data)["Kalle.zip"]["commit"])
    assert resp.json()["status"] == "imported"
    assert propose(client, files, state)["counts"]["done"] == 2


def test_commit_errors(client, config):
    resp = upload(client, pdfs.a4_pdf(), "a.pdf", "a.pdf")
    staged_id = resp.json()["files"][0]["id"]
    body = {"key": "a.pdf", "name": "", "tags": {},
            "files": [{"staged_id": staged_id, "kind": "pattern"}], "cover": None}
    resp = client.post("/import", json=body)
    assert resp.status_code == 422 and "name" in resp.json()["errors"]
    resp = client.post("/import", json={**body, "name": "A", "files": []})
    assert resp.status_code == 422 and "files" in resp.json()["errors"]
    shutil.rmtree(config.staging_dir / staged_id)
    resp = client.post("/import", json={**body, "name": "A"})
    assert resp.status_code == 409
    assert resp.json()["status"] == "missing_uploads" and resp.json()["missing"] == [staged_id]


def test_expired_uploads_are_uploaded_again(client, config):
    resp = upload(client, pdfs.a4_pdf(), "a.pdf", "a.pdf")
    upload_id = resp.json()["upload_id"]
    shutil.rmtree(config.staging_dir / upload_id)
    data = propose(client, [{"path": "a.pdf", "size": 1, "upload_id": upload_id}])
    assert data["expired"] == ["a.pdf"] and data["upload"] == ["a.pdf"]


def test_rejected_and_duplicate_files(client, conn, config):
    data = pdfs.a4_pdf(pages=2)
    create_pattern(conn, config, "Stará", files={"old.pdf": data})
    dup = upload(client, data, "kopie.pdf", "R/kopie.pdf").json()
    bad = upload(client, pdfs.broken_pdf(), "vadny.pdf", "R/vadny.pdf")
    assert bad.status_code == 422
    files = [{"path": "R/kopie.pdf", "upload_id": dup["upload_id"]},
             {"path": "R/vadny.pdf", "error": bad.json()["error"]}]
    data = propose(client, files, {"modes": {"R": "single"}})
    (row,) = rows(data).values()
    kopie, vadny = row["files"]
    assert kopie["duplicate"] and not kopie["import"]
    assert kopie["duplicates"][0]["pattern_name"] == "Stará"
    assert vadny["error"] and not vadny["import"]
    assert row["status"] == "excluded"


def test_cover_failure_warning(client, monkeypatch):
    resp = upload(client, pdfs.a4_pdf(), "a.pdf", "a.pdf")
    staged_id = resp.json()["files"][0]["id"]

    def broken(path, file_type, name=None):
        raise covers.CoverError(name or "x")

    monkeypatch.setattr(covers, "make_cover", broken)
    resp = client.post("/import", json={"name": "A", "files": [{"staged_id": staged_id}],
                                        "cover": {"staged_id": staged_id}})
    assert resp.status_code == 200
    assert resp.json()["status"] == "imported" and resp.json()["warning"]


def test_bad_request_bodies(client):
    assert client.post("/import/proposal", json={"files": "x", "state": 5}).status_code == 200
    assert client.post("/import", json={"files": [{"staged_id": "../../x"}],
                                        "name": "A"}).status_code == 409
    assert client.post("/import/proposal", content=b"nope",
                       headers={"Content-Type": "application/json"}).status_code == 422
