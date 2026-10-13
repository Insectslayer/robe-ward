"""Settings → Lists pages and the trash pages/routes (TestClient)."""

import html
import json
import re

import pytest

from robeward import sizes, storage
from robeward.models import patterns as pm
from robeward.models import tags as tm
from robeward.models import vocab_admin as va
from robeward.web import flash
from tests.test_vocab_admin import _with_files, builtin, eu_sizes, make_pattern

VOCABS = ["garment_type", "audience", "general", "size_system", "measurement_type"]


# --- settings pages -----------------------------------------------------------------------

@pytest.mark.parametrize("vocab", VOCABS)
def test_list_pages_render(client, conn, vocab):
    if vocab == "general":
        va.create_entry(conn, "general", "Linen")
    r = client.get(f"/settings/lists/{vocab}")
    assert r.status_code == 200
    assert 'aria-current="page"' in r.text and "Used by" in r.text


def test_settings_redirects_and_404(client):
    r = client.get("/settings", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/settings/lists/garment_type"
    assert client.get("/settings/lists/nope").status_code == 404
    assert client.post("/settings/lists/nope", data={"name": "x"}).status_code == 404
    assert client.get("/settings/lists/garment_type/99999", follow_redirects=False
                      ).status_code == 404


def test_create_rename_hide_reorder_via_routes(client, conn):
    r = client.post("/settings/lists/general", data={"name": "Linen"}, follow_redirects=False)
    assert r.status_code == 303
    tag = tm.find_tag(conn, "general", "linen")
    assert r.headers["location"] == f"/settings/lists/general#entry-{tag['id']}"
    r = client.post("/settings/lists/general", data={"name": "LINEN"})
    assert r.status_code == 422 and "already in this list" in r.text

    dress = builtin(conn, "tags", "dress", "garment_type")
    url = f"/settings/lists/garment_type/{dress}"
    assert client.post(url, data={"action": "rename", "name": "Frock"}).status_code == 200
    assert tm.get_tag(conn, dress)["name"] == "Frock"
    page = client.get("/settings/lists/garment_type").text
    assert "Default name: Dress" in page and "Reset to default name" in page
    client.post(url, data={"action": "reset_name"})
    assert tm.get_tag(conn, dress)["name"] is None
    r = client.post(url, data={"action": "rename", "name": "Skirt"})
    assert r.status_code == 422 and "already in this list" in r.text

    client.post(url, data={"action": "hide"})
    assert tm.get_tag(conn, dress)["is_hidden"]
    assert "Dress" not in [s["name"] for s in client.get("/suggest/garment_type?q=dr").json()]
    client.post(url, data={"action": "show"})
    assert not tm.get_tag(conn, dress)["is_hidden"]

    first = va.list_entries(conn, "garment_type")[0]["id"]
    client.post(f"/settings/lists/garment_type/{first}", data={"action": "down"})
    assert va.list_entries(conn, "garment_type")[1]["id"] == first
    assert client.post(url, data={"action": "bogus"}).status_code == 400


def test_delete_and_merge_via_routes(client, conn):
    linen = va.create_entry(conn, "general", "Linen")
    flax = va.create_entry(conn, "general", "Flax")
    pid = make_pattern(conn, "Ella", [linen, flax])
    page = client.get("/settings/lists/general").text
    assert "“Linen” is used by 1 pattern." in page

    r = client.post(f"/settings/lists/general/{flax}/merge", data={"target": str(linen)},
                    follow_redirects=False)
    assert r.status_code == 303
    assert [t["id"] for t in tm.pattern_tags(conn, pid)["general"]] == [linen]
    r = client.post(f"/settings/lists/general/{linen}/merge", data={})
    assert r.status_code == 422

    r = client.post(f"/settings/lists/general/{linen}/delete", follow_redirects=False)
    assert r.status_code == 303 and tm.get_tag(conn, linen) is None
    dress = builtin(conn, "tags", "dress", "garment_type")
    r = client.post(f"/settings/lists/garment_type/{dress}/delete")
    assert r.status_code == 422 and tm.get_tag(conn, dress) is not None
    assert client.post(f"/settings/lists/audience/{dress}/delete").status_code == 404


def test_merge_measurement_types_route(client, conn):
    _, eu = eu_sizes(conn)
    bust = builtin(conn, "measurement_types", "bust")
    chest = va.create_entry(conn, "measurement_type", "Chest")
    pid = make_pattern(conn, "A", size_ids=[eu["36"]],
                       chart={(eu["36"], bust): 84.0, (eu["36"], chest): 85.0})
    r = client.post(f"/settings/lists/measurement_type/{chest}/merge", data={"target": bust},
                    follow_redirects=False)
    assert r.status_code == 303
    assert sizes.get_chart(conn, pid) == {(eu["36"], bust): 84.0}


def test_size_system_pages(client, conn):
    r = client.post("/settings/lists/size_system", data={"name": "Named", "sizes": "0, 2, 4"},
                    follow_redirects=False)
    assert r.status_code == 303
    sid = next(s["id"] for s in sizes.list_systems(conn) if s["name"] == "Named")
    r = client.post("/settings/lists/size_system", data={"name": "Other", "sizes": ""})
    assert r.status_code == 422
    page = client.get(f"/settings/lists/size_system/{sid}")
    assert page.status_code == 200 and "Sizes of Named" in page.text

    base = f"/settings/lists/size_system/{sid}/sizes"
    assert client.post(base, data={"labels": "6, 8"}, follow_redirects=False).status_code == 303
    r = client.post(base, data={"labels": "8"})
    assert r.status_code == 422 and "already in this system" in r.text
    ids = {s["label"]: s["id"] for s in sizes.get_system(conn, sid)["sizes"]}
    client.post(f"{base}/{ids['8']}", data={"action": "rename", "label": "10"})
    client.post(f"{base}/{ids['8']}", data={"action": "up"})
    assert [s["label"] for s in sizes.get_system(conn, sid)["sizes"]] == ["0", "2", "4", "10", "6"]

    pid = make_pattern(conn, "A", size_ids=[ids["0"], ids["2"]])
    page = client.get(f"/settings/lists/size_system/{sid}").text
    assert "Size 0 is used by 1 pattern." in page
    r = client.post(f"{base}/{ids['0']}/delete", follow_redirects=False)
    assert r.status_code == 303
    assert sizes.pattern_size_ids(conn, pid) == [ids["2"]]
    # Size of another system → 404.
    _, eu = eu_sizes(conn)
    assert client.post(f"{base}/{eu['36']}/delete").status_code == 404
    # Size systems can't be merged.
    letter = builtin(conn, "size_systems", "letter")
    assert client.post(f"/settings/lists/size_system/{sid}/merge",
                       data={"target": letter}).status_code == 404


def test_hidden_measurement_type_stays_in_edit_form(client, conn):
    _, eu = eu_sizes(conn)
    neck = builtin(conn, "measurement_types", "neck")
    pid = make_pattern(conn, "A", size_ids=[eu["36"]], chart={(eu["36"], neck): 34.0})
    va.set_hidden(conn, "measurement_type", neck, True)
    page = client.get(f"/patterns/{pid}/edit").text
    raw = re.search(r'id="pattern-form-data">(.*?)</script>', page, re.S).group(1)
    data = json.loads(html.unescape(raw))
    assert neck in [m["id"] for m in data["measurement_types"]]
    assert neck in data["chart_columns"]
    # A new pattern isn't offered the hidden type.
    raw = re.search(r'id="pattern-form-data">(.*?)</script>',
                    client.get("/patterns/new").text, re.S).group(1)
    assert neck not in [m["id"] for m in json.loads(html.unescape(raw))["measurement_types"]]


# --- trash --------------------------------------------------------------------------------

def test_delete_flash_undo_restore(client, conn):
    pid = make_pattern(conn, "Ella <b>")
    r = client.post(f"/patterns/{pid}/delete", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/"
    assert f"{flash.COOKIE}=trashed.{pid}" in r.headers["set-cookie"]
    home = client.get("/")
    assert "Pattern moved to the trash." in home.text
    assert f'action="/patterns/{pid}/restore"' in home.text
    # Shown once.
    assert "Pattern moved to the trash." not in client.get("/").text

    r = client.post(f"/patterns/{pid}/restore", data={"next": f"/patterns/{pid}"},
                    follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"/patterns/{pid}"
    assert pm.get_pattern(conn, pid) is not None
    assert "Pattern restored." in client.get(f"/patterns/{pid}").text
    # Unsafe next falls back to /trash.
    r = client.post(f"/patterns/{pid}/restore", data={"next": "//evil.example"},
                    follow_redirects=False)
    assert r.headers["location"] == "/trash"


def test_flash_cookie_is_not_echoed(client):
    client.cookies.set(flash.COOKIE, "<script>alert(1)</script>")
    r = client.get("/")
    assert "<script>alert(1)</script>" not in r.text
    client.cookies.set(flash.COOKIE, "unknown.5")
    assert 'class="flash' not in client.get("/").text


def test_trash_page_purge_and_empty(client, conn, config):
    pid, fid = _with_files(conn, config, "Ella")
    other, _ = _with_files(conn, config, "Mia")
    active = make_pattern(conn, "Active")
    assert "The trash is empty." in client.get("/trash").text
    pm.trash_pattern(conn, pid)
    pm.trash_pattern(conn, other)
    page = client.get("/trash").text
    assert "Ella" in page and "Mia" in page and "Active" not in page
    assert "Empty trash" in page and "Deleted " in page

    # Only trashed patterns can be purged.
    assert client.post(f"/patterns/{active}/purge").status_code == 404
    r = client.post(f"/patterns/{pid}/purge", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/trash"
    assert pm.get_pattern(conn, pid, include_deleted=True) is None
    assert not storage.pattern_dir(config, pid).exists()
    assert not storage.thumbs_dir(config, fid).exists()
    assert "Pattern deleted permanently." in client.get("/trash").text

    r = client.post("/trash/empty", follow_redirects=False)
    assert r.status_code == 303
    assert pm.list_patterns(conn, deleted=True) == []
    assert pm.get_pattern(conn, active) is not None
    assert "Trash emptied." in client.get("/trash").text


def test_trash_retention_at_startup(config, conn):
    from robeward.web.app import create_app

    pid, _ = _with_files(conn, config)
    pm.trash_pattern(conn, pid)
    from robeward.db import transaction

    with transaction(conn):
        conn.execute("UPDATE patterns SET deleted_at = '2000-01-01T00:00:00+00:00'")
    config.trash_retention_days = 7
    create_app(config)
    assert pm.get_pattern(conn, pid, include_deleted=True) is None
    assert not storage.pattern_dir(config, pid).exists()


def test_htmx_redirects(client, conn):
    pid = make_pattern(conn, "A")
    r = client.post(f"/patterns/{pid}/delete", headers={"HX-Request": "true"},
                    follow_redirects=False)
    assert r.headers["HX-Redirect"] == "/"
    r = client.post(f"/patterns/{pid}/restore", headers={"HX-Request": "true"},
                    follow_redirects=False)
    assert r.headers["HX-Redirect"] == "/trash"
