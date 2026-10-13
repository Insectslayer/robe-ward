"""Bulk import web flow: /import page, /import/proposal and the commit (POST /import)."""

from __future__ import annotations

import pytest

from robeward import storage
from robeward.models import files, patterns, tags
from tests.pdfs import A0, A4, make_pdf


def upload(client, path, name=None):
    r = client.post("/uploads", files={"file": (name or path.name, path.read_bytes(),
                                                "application/pdf")})
    assert r.status_code == 200, r.text
    return r.json()["files"][0]["upload_id"]


def proposal(client, files, known=None):
    body = {"files": files}
    if known is not None:
        body["known"] = known
    r = client.post("/import/proposal", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def commit(client, *rows):
    r = client.post("/import", json={"rows": list(rows)})
    assert r.status_code == 200, r.text
    return r.json()["results"]


@pytest.fixture
def pdfs(tmp_path):
    d = tmp_path / "src"
    return {
        "ella_instr": make_pdf(d / "Ella_Instructions.pdf", pages=3),
        "ella_a0": make_pdf(d / "Ella_A0.pdf", size_mm=A0),
        "coat": make_pdf(d / "Coat_A4.pdf", size_mm=A4, pages=4),
        "top": make_pdf(d / "Wrap_Top.pdf", pages=2),
    }


def test_import_page(client):
    r = client.get("/import")
    assert r.status_code == 200
    assert 'x-data="bulkImport"' in r.text
    assert "/static/js/import.js" in r.text and "/static/css/import.css" in r.text
    assert "webkitdirectory" in r.text
    assert 'data-scope="row"' in r.text


def test_plan_reports_skipped_and_importable(client):
    plan = proposal(client, [
        {"path": "Ella/Ella.PDF", "root": "b1"},
        {"path": "Ella/cover.jpg", "root": "b1"},
        {"path": "Ella\\._Ella.pdf", "root": "b1"},
        {"path": "loose.pdf", "root": ""},
        {"path": "", "root": ""},
    ])
    assert plan["importable"] == [0, 3]
    assert [(s["index"], s["path"], s["reason"]) for s in plan["skipped"]] == [
        (1, "Ella/cover.jpg", "Not a PDF file"),
        (2, "Ella/._Ella.pdf", "Hidden or system file")]
    assert plan["rows"] == []


def test_upload_proposal_commit(client, conn, pdfs):
    ids = {k: upload(client, p) for k, p in pdfs.items()}
    prop = proposal(client, [
        {"path": "Ella/Ella_Instructions.pdf", "root": "b1", "upload_id": ids["ella_instr"]},
        {"path": "Ella/A0/Ella_A0.pdf", "root": "b1", "upload_id": ids["ella_a0"]},
        {"path": "Coat_A4.pdf", "root": "", "upload_id": ids["coat"]},
        {"path": "Wrap_Top.pdf", "root": "", "upload_id": ids["top"]},
    ])
    rows = prop["rows"]
    assert [(r["name"], r["folder"], r["included"]) for r in rows] == [
        ("Coat", None, True), ("Ella", "Ella", True), ("Wrap Top", None, True)]
    ella = rows[1]
    assert [(f["path"], f["role"], f["included"]) for f in ella["files"]] == [
        ("Ella/A0/Ella_A0.pdf", "copyshop", True),
        ("Ella/Ella_Instructions.pdf", "instructions", True)]
    assert ella["files"][0]["paper_size"] == "A0" and ella["files"][1]["page_count"] == 3
    assert ella["files"][0]["upload_id"] == ids["ella_a0"]

    results = commit(client, {
        "name": "  Ella   Dress ", "designer": "Named",
        "tags": {"garment_type": ["id:1", "new:Gown"], "audience": ["new:women"],
                 "general": ["new:summer"]},
        "files": [{"upload_id": f["upload_id"], "role": f["role"]} for f in ella["files"]],
    })
    assert results[0]["ok"] is True and results[0]["name"] == "Ella Dress"
    pid = results[0]["pattern_id"]
    assert results[0]["url"] == f"/patterns/{pid}"
    p = patterns.get_pattern(conn, pid)
    assert p["name"] == "Ella Dress" and p["designer"] == "Named"
    stored = files.list_files(conn, pid)
    assert [(f["original_filename"], f["role"]) for f in stored] == [
        ("Ella_A0.pdf", "copyshop"), ("Ella_Instructions.pdf", "instructions")]
    ptags = tags.pattern_tags(conn, pid)
    assert [t["display_name"] for t in ptags["garment_type"]] == ["Dress", "Gown"]
    assert [t["slug"] for t in ptags["audience"]] == ["women"]
    assert [t["name"] for t in ptags["general"]] == ["summer"]
    assert client.get(f"/patterns/{pid}").status_code == 200


def test_duplicates_are_marked_and_excluded(client, conn, pdfs, tmp_path):
    first = upload(client, pdfs["coat"])
    assert commit(client, {"name": "Coat", "files": [{"upload_id": first}]})[0]["ok"]

    again = upload(client, pdfs["coat"], "Coat copy.pdf")
    top1 = upload(client, pdfs["top"])
    top2 = upload(client, pdfs["top"], "Wrap_Top (1).pdf")
    new = upload(client, pdfs["ella_a0"])
    rows = proposal(client, [
        {"path": "Old/Coat copy.pdf", "root": "b1", "upload_id": again},
        {"path": "Old/Ella_A0.pdf", "root": "b1", "upload_id": new},
        {"path": "Wrap_Top.pdf", "upload_id": top1},
        {"path": "Wrap_Top (1).pdf", "upload_id": top2},
    ])["rows"]
    by_name = {r["name"]: r for r in rows}
    old = by_name["Old"]
    assert old["included"] is True  # one new file left
    dup = next(f for f in old["files"] if f["path"] == "Old/Coat copy.pdf")
    assert dup["included"] is False
    assert dup["duplicates"] == [{"pattern_id": 1, "pattern_name": "Coat", "in_trash": False}]
    assert [f["included"] for f in by_name["Wrap Top"]["files"]] == [True]
    second = by_name["Wrap Top (1)"]
    assert second["included"] is False
    assert second["files"][0]["batch_duplicate_of"] == "Wrap_Top.pdf"

    # Files already in the review table from an earlier batch count as batch duplicates.
    third = upload(client, pdfs["top"], "Wrap again.pdf")
    rows = proposal(client, [{"path": "Wrap again.pdf", "upload_id": third}],
                    known=[{"sha256": by_name["Wrap Top"]["files"][0]["sha256"],
                            "path": "Wrap_Top.pdf"}])["rows"]
    assert rows[0]["included"] is False
    assert rows[0]["files"][0]["batch_duplicate_of"] == "Wrap_Top.pdf"


def test_expired_upload_in_proposal(client, config, pdfs):
    token = upload(client, pdfs["top"])
    storage.discard_staged(config, token)
    prop = proposal(client, [{"path": "Wrap_Top.pdf", "upload_id": token},
                             {"path": "x.pdf", "upload_id": "../../etc"}])
    assert prop["rows"] == []
    assert [m["path"] for m in prop["missing"]] == ["Wrap_Top.pdf", "x.pdf"]


def test_partial_failures(client, conn, config, pdfs):
    ok_id = upload(client, pdfs["coat"])
    expired = upload(client, pdfs["top"])
    storage.discard_staged(config, expired)
    other = upload(client, pdfs["ella_a0"])
    results = commit(
        client,
        {"name": "", "files": [{"upload_id": other}]},
        {"name": "Coat", "files": [{"upload_id": ok_id, "role": "bogus"}]},
        {"name": "Top", "files": [{"upload_id": expired}]},
        {"name": "No files", "files": []},
        {"name": "x" * 201, "files": [{"upload_id": other}]},
        {"name": "Tag", "tags": {"general": ["new:" + "t" * 61]},
         "files": [{"upload_id": other}]},
        "garbage",
    )
    assert [r["ok"] for r in results] == [False, True, False, False, False, False, False]
    assert results[0]["error"] == "Enter a name." and results[0]["field"] == "name"
    assert "expired" in results[2]["error"]
    assert results[3]["error"] == "Include at least one file."
    assert "too long" in results[4]["error"] and "too long" in results[5]["error"]
    assert [p["name"] for p in patterns.list_patterns(conn)] == ["Coat"]
    coat = files.list_files(conn, results[1]["pattern_id"])
    assert [f["role"] for f in coat] == ["print"]  # invalid role → suggested role
    # The failed rows' upload is still staged, so the row can be fixed and retried.
    retry = commit(client, {"name": "Ella", "files": [{"upload_id": other}]})
    assert retry[0]["ok"]


def test_unexpected_error_in_one_row(client, conn, pdfs, monkeypatch):
    from robeward.web.routes import imports

    a, b = upload(client, pdfs["coat"]), upload(client, pdfs["top"])
    real = imports.import_row

    def flaky(conn, config, row):
        if row.name == "Bad":
            raise RuntimeError("boom")
        return real(conn, config, row)

    monkeypatch.setattr(imports, "import_row", flaky)
    results = commit(client, {"name": "Bad", "files": [{"upload_id": a}]},
                     {"name": "Good", "files": [{"upload_id": b}]})
    assert results[0] == {"ok": False, "error": "This pattern could not be imported."}
    assert results[1]["ok"]
    assert [p["name"] for p in patterns.list_patterns(conn)] == ["Good"]


def test_bad_requests(client):
    assert client.post("/import", content=b"{nope",
                       headers={"content-type": "application/json"}).status_code == 400
    assert client.post("/import", json={"rows": []}).status_code == 400
    assert client.post("/import/proposal", json={"files": "x"}).status_code == 400
    r = client.post("/import", json={"rows": [{}]},
                    headers={"origin": "http://evil.example"})
    assert r.status_code == 403
