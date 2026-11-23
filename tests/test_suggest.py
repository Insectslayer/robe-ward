from robeward.models import tags as tags_model


def test_tag_suggestions_fold_and_prefix_first(client):
    items = client.get("/suggest/garment_type", params={"q": "ša"}).json()
    assert [i["name"] for i in items] == ["Šaty"]
    assert set(items[0]) == {"id", "name", "color"}
    # "s" matches diacritic-insensitively: names (or words) starting with it first, then names
    # containing it, each group in Czech alphabetical order (s before š).
    names = [i["name"] for i in client.get("/suggest/garment_type", params={"q": "S"}).json()]
    assert names[:7] == ["Na spaní", "Spodní prádlo", "Sportovní", "Sukně", "Svetr", "Šaty",
                         "Šortky"]
    assert names[7:] == ["Košile", "Taška", "Vesta"]
    names = [i["name"] for i in client.get("/suggest/fabric", params={"q": "na"}).json()]
    assert names == ["Bavlna", "Džínovina", "Teplákovina", "Vlna"]


def test_tag_suggestions_empty_query_and_hidden(client, conn):
    all_items = client.get("/suggest/audience").json()
    assert [i["name"] for i in all_items] == [t["name"] for t in
                                              tags_model.list_tags(conn, "audience")]
    tag_id = tags_model.find_or_create(conn, "general", "Léto")
    assert [i["id"] for i in client.get("/suggest/general?q=LETO").json()] == [tag_id]
    conn.execute("UPDATE tags SET is_hidden = 1 WHERE id = ?", (tag_id,))
    assert client.get("/suggest/general?q=leto").json() == []


def test_suggest_unknown_vocab(client):
    assert client.get("/suggest/colors").status_code == 404


def test_size_system_suggestions(client):
    items = client.get("/suggest/size_system", params={"q": "eu"}).json()
    assert [i["kind"] for i in items] == ["EU"]
    labels = [s["label"] for s in items[0]["sizes"]]
    assert labels[:3] == ["30", "32", "34"]
    everything = client.get("/suggest/size_system").json()
    assert {"EU", "US", "UK", "Mezinárodní", "Dětské"} <= {i["kind"] for i in everything}


def test_cover_suggestion(client):
    files = [
        {"id": "a", "name": "Ella návod.pdf", "type": "pdf", "kind": "instructions"},
        {"id": "b", "name": "Ella A0.pdf", "type": "pdf", "kind": "pattern"},
    ]
    assert client.post("/suggest/cover", json=files).json() == {"id": "a"}
    files.append({"id": "c", "name": "foto.jpg", "type": "jpeg", "kind": "other"})
    assert client.post("/suggest/cover", json=files).json() == {"id": "c"}
    assert client.post("/suggest/cover", json=[]).json() == {"id": None}


def test_create_size_system(client, conn):
    resp = client.post("/sizes", json={"kind": "Named", "labels": "0, 2, 4, 2"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["kind"] == "Named"
    assert [s["label"] for s in body["sizes"]] == ["0", "2", "4"]
    rows = conn.execute("SELECT label FROM sizes WHERE kind = 'Named' ORDER BY sort_order")
    assert [r[0] for r in rows] == ["0", "2", "4"]


def test_create_size_system_errors(client):
    resp = client.post("/sizes", json={"kind": "eu", "labels": "1, 2"})
    assert resp.status_code == 422
    assert "už existuje" in resp.json()["errors"]["kind"]
    resp = client.post("/sizes", json={"kind": "Nová", "labels": " , "})
    assert resp.status_code == 422
    assert "labels" in resp.json()["errors"]
    resp = client.post("/sizes", json={"kind": "Další", "labels": ["A", "B"]})
    assert resp.status_code == 200
    assert [s["label"] for s in resp.json()["sizes"]] == ["A", "B"]
