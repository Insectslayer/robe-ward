import re

from robeward import search
from robeward.models import patterns
from robeward.models import sizes as sizes_model
from robeward.models import tags as tags_model
from tests.helpers import create_pattern


def tag_id(conn, kind, name):
    return tags_model.find_by_name(conn, kind, name)["id"]


def size_id(conn, kind, label):
    return conn.execute("SELECT id FROM sizes WHERE kind = ? AND label = ?",
                        (kind, label)).fetchone()[0]


def pattern_sizes(conn, pid):
    return [(s["kind"], s["label"]) for g in sizes_model.sizes_for_pattern(conn, pid)
            for s in g["sizes"]]


def found(conn, q):
    return sorted(r[0] for r in conn.execute(
        "SELECT rowid FROM patterns_fts WHERE patterns_fts MATCH ?",
        (search.match_expression(q),)))


def post(client, url, **data):
    return client.post(url, data=data, follow_redirects=False)


def test_redirects_and_tabs(client):
    for url in ("/settings", "/settings/lists"):
        resp = client.get(url, follow_redirects=False)
        assert resp.status_code == 303
        assert resp.headers["location"] == "/settings/lists/garment_type"
    page = client.get("/settings/lists/garment_type").text
    for label in ("Typy oděvů", "Pro koho", "Látky", "Štítky", "Velikosti"):
        assert label in page
    assert "Šaty" in page and "vestavěná" in page
    assert client.get("/settings/lists/nope").status_code == 404
    assert client.get("/settings/sizes").status_code == 200


def test_usage_counts_include_trash(client, conn, config):
    pid = create_pattern(conn, config, "Ella", tags={"general": ["léto"]})
    create_pattern(conn, config, "Bella", tags={"general": ["léto"]})
    patterns.trash(conn, pid)
    page = client.get("/settings/lists/general").text
    assert "léto" in page and "2 střihy" in page


def test_create_and_rename_unique(client, conn, config):
    resp = post(client, "/settings/lists/general", name="Léto")
    assert resp.status_code == 303
    assert resp.headers["location"].startswith("/settings/lists/general#t")
    assert resp.cookies.get("rw_flash") == "saved"
    resp = post(client, "/settings/lists/general", name="leto")
    assert resp.status_code == 400 and "už v tomto seznamu je" in resp.text
    zima = tags_model.find_or_create(conn, "general", "Zima")
    pid = create_pattern(conn, config, "Ella", tags={"general": ["Zima"]})
    before = patterns.get(conn, pid)["updated_at"]
    resp = post(client, f"/settings/lists/general/{zima}", action="rename", name="Mrazy")
    assert resp.status_code == 303
    assert resp.headers["location"] == f"/settings/lists/general#t{zima}"
    assert tags_model.get_tag(conn, zima)["name"] == "Mrazy"
    assert found(conn, "mrazy") == [pid] and patterns.get(conn, pid)["updated_at"] == before
    resp = post(client, f"/settings/lists/general/{zima}", action="rename", name="LÉTO")
    assert resp.status_code == 400 and 'value="LÉTO"' in resp.text
    # A tag id from another list is not found under this kind.
    dress = tag_id(conn, "garment_type", "Šaty")
    assert post(client, f"/settings/lists/general/{dress}", action="hide").status_code == 404


def test_hide_show_color_reorder(client, conn):
    men = tag_id(conn, "audience", "Muži")
    url = f"/settings/lists/audience/{men}"
    post(client, url, action="hide")
    assert tags_model.get_tag(conn, men)["is_hidden"] == 1
    assert "skrytá" in client.get("/settings/lists/audience").text
    post(client, url, action="show")
    assert tags_model.get_tag(conn, men)["is_hidden"] == 0
    post(client, url, action="color", color="purple")
    assert tags_model.get_tag(conn, men)["color"] == "purple"
    assert post(client, url, action="color", color="nope").status_code == 400
    post(client, url, action="color", color="")
    assert tags_model.get_tag(conn, men)["color"] is None
    post(client, url, action="up")
    assert [t["name"] for t in tags_model.list_tags(conn, "audience")][:2] == ["Muži", "Ženy"]
    post(client, url, action="down")
    assert [t["name"] for t in tags_model.list_tags(conn, "audience")][:2] == ["Ženy", "Muži"]
    assert post(client, url, action="explode").status_code == 400


def test_delete_user_tag_and_refuse_builtin(client, conn, config):
    pid = create_pattern(conn, config, "Ella", tags={"general": ["léto"]})
    summer = tag_id(conn, "general", "léto")
    page = client.get("/settings/lists/general").text
    assert "Odebere se z 1 střihu" in page
    resp = post(client, f"/settings/lists/general/{summer}/delete")
    assert resp.status_code == 303
    assert tags_model.get_tag(conn, summer) is None and found(conn, "leto") == []
    assert patterns.get(conn, pid) is not None
    dress = tag_id(conn, "garment_type", "Šaty")
    resp = post(client, f"/settings/lists/garment_type/{dress}/delete")
    assert resp.status_code == 400 and "nelze smazat" in resp.text
    assert tags_model.get_tag(conn, dress) is not None


def test_merge(client, conn, config):
    a = create_pattern(conn, config, "A", tags={"garment_type": ["Šaty"]})
    b = create_pattern(conn, config, "B", tags={"garment_type": ["Šaty", "Top"]})
    dress, top = tag_id(conn, "garment_type", "Šaty"), tag_id(conn, "garment_type", "Top")
    resp = post(client, f"/settings/lists/garment_type/{dress}/merge", target=str(top))
    assert resp.status_code == 303
    assert resp.headers["location"] == f"/settings/lists/garment_type#t{top}"
    assert tags_model.get_tag(conn, dress)["is_hidden"] == 1  # built-in: hidden, not deleted
    for pid in (a, b):
        assert [t["id"] for t in tags_model.tags_by_kind_for_pattern(conn, pid)["garment_type"]] \
            == [top]
    assert found(conn, "saty") == [] and found(conn, "top") == [a, b]
    # User tag source is deleted.
    user = tags_model.find_or_create(conn, "garment_type", "Šatovka")
    post(client, f"/settings/lists/garment_type/{user}/merge", target=str(top))
    assert tags_model.get_tag(conn, user) is None
    # Bad targets.
    linen = tag_id(conn, "fabric", "Len")
    assert post(client, f"/settings/lists/garment_type/{top}/merge",
                target=str(linen)).status_code == 400
    assert post(client, f"/settings/lists/garment_type/{top}/merge",
                target="").status_code == 400


def test_sizes_page_and_add(client, conn):
    page = client.get("/settings/sizes").text
    assert "Mezinárodní" in page and "Barva pro celou soustavu" in page
    post(client, "/settings/sizes/system", kind="EU", action="color", color="teal")
    resp = post(client, "/settings/sizes", kind="EU", labels="68, 70", form_key="add-k1")
    assert resp.status_code == 303 and resp.headers["location"].startswith("/settings/sizes?open=")
    new = size_id(conn, "EU", "70")
    assert conn.execute("SELECT c.slug FROM sizes s JOIN colors c ON c.id = s.color_id "
                        "WHERE s.id = ?", (new,)).fetchone()[0] == "teal"
    resp = post(client, "/settings/sizes", kind="EU", labels="68", form_key="add-k1")
    assert resp.status_code == 400 and "už v soustavě jsou" in resp.text
    # A new kind creates a system.
    post(client, "/settings/sizes", kind="Named", labels="0, 2, 4")
    assert "Named" in client.get("/settings/sizes").text
    resp = post(client, "/settings/sizes", kind="", labels="1")
    assert resp.status_code == 400


def test_system_rename(client, conn, config):
    pid = create_pattern(conn, config, "Ella", sizes={"UK": ["8", "10"]})
    before = patterns.get(conn, pid)["updated_at"]
    resp = post(client, "/settings/sizes/system", kind="UK", action="rename", name="Britské")
    assert resp.status_code == 303 and "#k" in resp.headers["location"]
    assert conn.execute("SELECT count(*) FROM sizes WHERE kind = 'Britské'").fetchone()[0] > 0
    assert pattern_sizes(conn, pid) == [("Britské", "8"), ("Britské", "10")]
    assert patterns.get(conn, pid)["updated_at"] == before
    resp = post(client, "/settings/sizes/system", kind="Britské", action="rename", name="eu")
    assert resp.status_code == 400 and "už existuje" in resp.text
    assert post(client, "/settings/sizes/system", kind="Nope", action="rename",
                name="X").status_code == 404


def test_size_actions_and_delete_used(client, conn, config):
    pid = create_pattern(conn, config, "Ella", sizes={"EU": ["40", "42"]})
    eu40 = size_id(conn, "EU", "40")
    url = f"/settings/sizes/{eu40}"
    assert post(client, url, action="rename", name="40/41").status_code == 303
    assert pattern_sizes(conn, pid) == [("EU", "40/41"), ("EU", "42")]
    assert post(client, url, action="rename", name="42").status_code == 400
    post(client, url, action="color", color="red")
    post(client, url, action="hide")
    assert conn.execute("SELECT is_hidden FROM sizes WHERE id = ?", (eu40,)).fetchone()[0] == 1
    post(client, url, action="show")
    post(client, url, action="up")
    labels = [r[0] for r in conn.execute(
        "SELECT label FROM sizes WHERE kind = 'EU' ORDER BY sort_order")]
    assert labels.index("40/41") < labels.index("38")
    page = client.get("/settings/sizes").text
    assert "Smazáním se z nich odebere" in page  # confirmation for a used size
    resp = post(client, f"{url}/delete")
    assert resp.status_code == 303
    assert conn.execute("SELECT 1 FROM sizes WHERE id = ?", (eu40,)).fetchone() is None
    assert pattern_sizes(conn, pid) == [("EU", "42")]
    assert post(client, f"{url}/delete").status_code == 404


def test_size_systems_are_collapsed_unless_opened(client):
    html = client.get("/settings/sizes").text
    assert '<details class="panel system stack"' in html
    assert " open>" not in html.split('id="new-system"')[0]
    html = client.get("/settings/sizes", params={"open": "EU"}).text
    states = dict((name, bool(flag)) for flag, name in re.findall(
        r'<details class="panel system stack" id="k\d+" ?(open)?>\s*<summary[^>]*>\s*'
        r'<h2>([^<]+)</h2>', html))
    assert states == {"Dětské": False, "EU": True, "Mezinárodní": False, "UK": False,
                      "US": False}
