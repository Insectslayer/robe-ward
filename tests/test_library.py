import re
from datetime import datetime

import pytest

from robeward.models import patterns
from robeward.models import tags as tags_model
from robeward.web.routes import library
from tests.helpers import create_pattern

HX = {"hx-request": "true"}


def names(html: str) -> list[str]:
    """Card names in page order."""
    return re.findall(r'<a class="name" href="/patterns/\d+">([^<]+)</a>', html)


def ids_in(html: str) -> list[int]:
    return [int(i) for i in re.findall(r'<article class="card" data-id="(\d+)"', html)]


def tag(conn, kind, name):
    return tags_model.find_by_name(conn, kind, name)["id"]


def size(conn, kind, label):
    return conn.execute("SELECT id FROM sizes WHERE kind = ? AND label = ?",
                        (kind, label)).fetchone()[0]


def grid(client, query: str = "") -> list[str]:
    resp = client.get(f"/?{query}", headers=HX)
    assert resp.status_code == 200
    return sorted(names(resp.text))


@pytest.fixture
def lib(conn, config):
    """Four patterns with different tags, sizes and flags."""
    return {
        "Ella": create_pattern(conn, config, "Šaty Ella",
                               tags={"garment_type": ["Šaty"], "audience": ["Ženy"],
                                     "fabric": ["Úplet"], "general": ["léto", "rychlovka"]},
                               sizes={"EU": ["38", "40"]}, is_favorite=True),
        "Chloe": create_pattern(conn, config, "Chloe",
                                tags={"garment_type": ["Top"], "audience": ["Ženy"],
                                      "fabric": ["Len"], "general": ["léto"]},
                                sizes={"Mezinárodní": ["S", "M"]}, is_made=True),
        "Hugo": create_pattern(conn, config, "Hugo",
                               tags={"garment_type": ["Košile"], "audience": ["Muži"],
                                     "fabric": ["Len"]},
                               sizes={"EU": ["44", "46"]}, notes="Pánská košile"),
        "Cora": create_pattern(conn, config, "Cora",
                               tags={"garment_type": ["Šaty", "Top"], "audience": ["Děti"]},
                               sizes={"Dětské": ["110", "116"]}),
    }


def test_empty_library(client):
    resp = client.get("/")
    assert resp.status_code == 200
    assert "Knihovna je zatím prázdná" in resp.text
    assert 'href="/patterns/new"' in resp.text and 'href="/import"' in resp.text


def test_full_page_and_partial(client, lib):
    resp = client.get("/")
    assert 'id="filters"' in resp.text and 'id="results"' in resp.text
    assert "4\u00a0střihy" in resp.text
    ella = lib["Ella"]
    assert f'src="/patterns/{ella}/cover.webp?w=320" loading="lazy"' in resp.text
    assert f'action="/patterns/{ella}/favorite"' in resp.text
    part = client.get("/?q=ella", headers=HX)
    assert "<html" not in part.text
    # The sidebar comes along out of band, so counts and checked entries stay current.
    assert '<div id="filters-wrap" hx-swap-oob="true">' in part.text
    assert part.headers["hx-push-url"] == "/?q=ella"
    assert names(part.text) == ["Šaty Ella"]
    # Back/Forward reloads ask for the full page.
    restore = client.get("/?q=ella", headers={**HX, "hx-history-restore-request": "true"})
    assert 'id="filters"' in restore.text


def test_card_content(client, lib):
    html = client.get("/?q=ella", headers=HX).text
    assert "Šaty</span>" in html and "EU 38–40" in html
    chloe = client.get("/?q=chloe", headers=HX).text
    assert "✓ Ušito" in chloe and "S–M</span>" in chloe


def test_or_facets(client, conn, lib):
    dress, top = tag(conn, "garment_type", "Šaty"), tag(conn, "garment_type", "Top")
    assert grid(client, f"gt={dress}") == ["Cora", "Šaty Ella"]
    assert grid(client, f"gt={dress}&gt={top}") == ["Chloe", "Cora", "Šaty Ella"]
    women, men = tag(conn, "audience", "Ženy"), tag(conn, "audience", "Muži")
    assert grid(client, f"aud={women}&aud={men}") == ["Chloe", "Hugo", "Šaty Ella"]
    linen = tag(conn, "fabric", "Len")
    assert grid(client, f"fab={linen}") == ["Chloe", "Hugo"]
    # Facets combine with AND.
    assert grid(client, f"fab={linen}&aud={women}") == ["Chloe"]
    # An id of another kind is ignored.
    assert grid(client, f"gt={linen}") == ["Chloe", "Cora", "Hugo", "Šaty Ella"]


def test_general_tags_are_and(client, conn, lib):
    summer, quick = tag(conn, "general", "léto"), tag(conn, "general", "rychlovka")
    assert grid(client, f"tag={summer}") == ["Chloe", "Šaty Ella"]
    assert grid(client, f"tag={summer}&tag={quick}") == ["Šaty Ella"]


def test_size_filter(client, conn, lib):
    eu40, eu46 = size(conn, "EU", "40"), size(conn, "EU", "46")
    assert grid(client, f"sys=EU&size={eu40}") == ["Šaty Ella"]
    assert grid(client, f"sys=EU&size={eu40}&size={eu46}") == ["Hugo", "Šaty Ella"]
    # A system alone: any size of it.
    assert grid(client, "sys=EU") == ["Hugo", "Šaty Ella"]
    # Sizes of another system than `sys` are ignored; without `sys` the sizes pick it.
    assert grid(client, f"sys=Dětské&size={eu40}") == ["Cora"]
    assert grid(client, f"size={eu46}") == ["Hugo"]


def test_made_and_favorite(client, lib):
    assert grid(client, "made=1") == ["Chloe"]
    assert grid(client, "made=0") == ["Cora", "Hugo", "Šaty Ella"]
    assert grid(client, "fav=1") == ["Šaty Ella"]
    assert grid(client, "made=1&fav=1") == []


def test_search(client, lib):
    assert grid(client, "q=saty") == ["Cora", "Šaty Ella"]  # name or garment-type tag
    assert grid(client, "q=%C5%A0ATY") == ["Cora", "Šaty Ella"]
    assert grid(client, "q=40") == grid(client, "q=EU+44") == []  # sizes only have a filter
    assert grid(client, "q=pansk") == ["Hugo"]  # notes, prefix, diacritics
    assert grid(client, "q=leto") == ["Chloe", "Šaty Ella"]
    assert grid(client, "q=%22%29%28*") == ["Chloe", "Cora", "Hugo", "Šaty Ella"]
    no = client.get("/?q=nic+takoveho", headers=HX).text
    assert "neodpovídá žádný střih" in no and 'href="/"' in no


def test_trashed_patterns_hidden(client, conn, lib):
    patterns.trash(conn, lib["Hugo"])
    assert grid(client, "q=pansk") == []
    assert "Hugo" not in grid(client)


def test_sort_orders(client, conn, config):
    for name in ("Čapka", "Hugo", "Chloe", "Cora", "abeceda"):
        create_pattern(conn, config, name)
    conn.execute("UPDATE patterns SET updated_at = '2030-01-01T00:00:00+00:00' "
                 "WHERE name = 'Hugo'")
    added = names(client.get("/", headers=HX).text)
    assert added == ["abeceda", "Cora", "Chloe", "Hugo", "Čapka"]
    by_name = names(client.get("/?sort=name", headers=HX).text)
    assert by_name == ["abeceda", "Cora", "Čapka", "Hugo", "Chloe"]  # ch after h
    assert names(client.get("/?sort=updated", headers=HX).text)[0] == "Hugo"
    assert client.get("/?sort=name", headers=HX).headers["hx-push-url"] == "/?sort=name"


def test_pagination(client, conn, config, monkeypatch):
    monkeypatch.setattr(library, "PAGE_SIZE", 3)
    for i in range(7):
        create_pattern(conn, config, f"P{i}")
    first = client.get("/?sort=name", headers=HX).text
    assert names(first) == ["P0", "P1", "P2"]
    assert 'hx-get="/?sort=name&amp;page=2" hx-trigger="revealed"' in first
    second = client.get("/?sort=name&page=2", headers=HX)
    assert names(second.text) == ["P3", "P4", "P5"]
    assert 'id="results-meta"' not in second.text and "hx-push-url" not in second.headers
    third = client.get("/?sort=name&page=3", headers=HX).text
    assert names(third) == ["P6"] and "revealed" not in third
    # Without JS: page=N renders pages 1..N.
    assert names(client.get("/?sort=name&page=2").text) == [f"P{i}" for i in range(6)]


def test_facets_counts_exclude_trash_and_hidden(client, conn, lib):
    patterns.trash(conn, lib["Cora"])
    html = client.get("/").text
    facet = html[html.index("Typ oděvu"):html.index("Pro koho")]
    assert re.search(r"Šaty</span>\s*<span class=\"muted small\"[^>]*>1</span>", facet)
    assert re.search(r"Top</span>\s*<span class=\"muted small\"[^>]*>1</span>", facet)
    assert "Sukně" not in facet  # unused
    assert "Dětské" not in html[html.index('name="sys"'):html.index("</select>",
                                                                        html.index('name="sys"'))]
    conn.execute("UPDATE tags SET is_hidden = 1 WHERE slug = 'shirt'")
    html = client.get("/").text
    facet = html[html.index("Typ oděvu"):html.index("Pro koho")]
    assert "Košile" not in facet
    # ...unless it is selected (so it can be unticked).
    shirt = tag(conn, "garment_type", "Košile")
    html = client.get(f"/?gt={shirt}").text
    facet = html[html.index("Typ oděvu"):html.index("Pro koho")]
    assert f'value="{shirt}" checked' in facet


def checked_flags(conn, pid):
    return tuple(conn.execute("SELECT is_made, is_favorite FROM patterns WHERE id = ?",
                              (pid,)).fetchone())


def test_bulk_ids(client, conn, lib):
    resp = client.post("/patterns/bulk", data={
        "action": "made", "ids": [lib["Ella"], lib["Hugo"]], "query": "sort=name"},
        follow_redirects=False)
    assert resp.status_code == 303 and resp.headers["location"] == "/?sort=name"
    assert checked_flags(conn, lib["Ella"])[0] == 1 and checked_flags(conn, lib["Hugo"])[0] == 1
    assert checked_flags(conn, lib["Cora"])[0] == 0
    client.post("/patterns/bulk", data={"action": "not_favorite", "ids": [lib["Ella"]]})
    assert checked_flags(conn, lib["Ella"])[1] == 0


def test_bulk_tags(client, conn, lib):
    summer = tag(conn, "general", "léto")
    wool = tag(conn, "fabric", "Vlna")
    client.post("/patterns/bulk", data={"action": "add_tags", "ids": [lib["Hugo"], lib["Cora"]],
                                        "tag_ids": [summer, wool]})
    assert grid(client, f"tag={summer}") == ["Chloe", "Cora", "Hugo", "Šaty Ella"]
    assert grid(client, "q=vlna") == ["Cora", "Hugo"]
    client.post("/patterns/bulk", data={"action": "remove_tags", "ids": [lib["Hugo"]],
                                        "tag_ids": [summer]})
    assert grid(client, f"tag={summer}") == ["Chloe", "Cora", "Šaty Ella"]
    resp = client.post("/patterns/bulk", data={"action": "add_tags", "ids": [lib["Hugo"]]})
    assert resp.status_code == 400
    assert client.post("/patterns/bulk", data={"action": "explode"}).status_code == 400


def test_bulk_all_matching(client, conn, lib):
    linen = tag(conn, "fabric", "Len")
    resp = client.post("/patterns/bulk", data={
        "action": "favorite", "all": "1", "query": f"fab={linen}", "ids": [lib["Ella"]]},
        follow_redirects=False)
    assert resp.headers["location"] == f"/?fab={linen}"
    assert grid(client, "fav=1") == ["Chloe", "Hugo", "Šaty Ella"]
    # Exclusions, and filters are re-validated (unknown params dropped).
    client.post("/patterns/bulk", data={
        "action": "made", "all": "1", "query": "q=saty&bogus=1", "exclude": [lib["Cora"]]})
    assert grid(client, "made=1") == ["Chloe", "Šaty Ella"]


def test_bulk_trash_and_undo(client, conn, config, lib):
    lone = create_pattern(conn, config, "Samotář")
    patterns.trash(conn, lone)
    women = tag(conn, "audience", "Ženy")
    resp = client.post("/patterns/bulk", data={"action": "trash", "all": "1",
                                               "query": f"aud={women}"}, follow_redirects=False)
    assert resp.status_code == 303
    cookie = resp.cookies.get("rw_flash")
    key, _, stamp = cookie.partition(":")
    assert key == "trashed_selection"
    page = client.get("/").text  # the next page shows the message with the Undo button
    assert f'action="/patterns/bulk/undo/{stamp}"' in page and "Vrátit zpět" in page
    assert grid(client) == ["Cora", "Hugo"]
    stamps = {r[0] for r in conn.execute(
        "SELECT deleted_at FROM patterns WHERE id IN (?, ?)", (lib["Ella"], lib["Chloe"]))}
    assert len(stamps) == 1
    assert int(datetime.fromisoformat(stamps.pop()).timestamp()) == int(stamp)
    resp = client.post(f"/patterns/bulk/undo/{stamp}", follow_redirects=False)
    assert resp.status_code == 303 and resp.cookies.get("rw_flash") == "restored_many"
    assert grid(client) == ["Chloe", "Cora", "Hugo", "Šaty Ella"]
    assert patterns.get(conn, lone) is None  # trashed separately: stays in the trash
    assert client.post(f"/patterns/bulk/undo/{stamp}").status_code == 404


def test_bulk_trash_stamp_is_unique(client, conn, lib):
    client.post("/patterns/bulk", data={"action": "trash", "ids": [lib["Ella"]]})
    client.post("/patterns/bulk", data={"action": "trash", "ids": [lib["Hugo"]]})
    stamps = [r[0] for r in conn.execute(
        "SELECT deleted_at FROM patterns WHERE id IN (?, ?)", (lib["Ella"], lib["Hugo"]))]
    assert stamps[0] != stamps[1]


def test_bulk_htmx_redirect(client, lib):
    resp = client.post("/patterns/bulk", data={"action": "made", "ids": [lib["Ella"]]},
                       headers=HX)
    assert resp.headers["hx-redirect"] == "/"


def test_filters_parse_canonical(conn, lib):
    from starlette.datastructures import QueryParams
    dress = tag(conn, "garment_type", "Šaty")
    f = library.Filters.parse(conn, QueryParams(
        f"q=%20a%20%20b&gt={dress}&gt=x&made=2&sort=nope&page=-3&fav=1"))
    assert f.query() == f"q=a+b&gt={dress}&fav=1"
    assert f.page == 1 and f.sort == "added" and f.active == 3


def test_counts_shown_and_total_with_filters(client, conn, lib):
    html = client.get("/").text
    assert "(4)" not in html  # no filters: one number
    ella_tag = tag(conn, "garment_type", "Šaty")
    html = client.get(f"/?gt={ella_tag}").text
    start = html.index('id="results-meta"')
    head = html[start:html.index("</div>", start)]
    assert "(4)" in head  # shown (total in the library)
    facet = html[html.index("Typ oděvu"):html.index("Pro koho")]
    # Šaty: Ella, Cora (both shown); Top: Chloe, Cora (only Cora shown); Košile: Hugo.
    assert re.search(r"Šaty</span>\s*<span[^>]*>2 \(2\)</span>", facet)
    assert re.search(r"Top</span>\s*<span[^>]*>1 \(2\)</span>", facet)
    assert re.search(r"Košile</span>\s*<span[^>]*>0 \(1\)</span>", facet)


def test_active_filter_chips_remove_one_filter(client, conn, lib):
    saty = tag(conn, "garment_type", "Šaty")
    html = client.get(f"/?q=ella&gt={saty}&fav=1").text
    chips = html[html.index('class="chips active-filters"'):]
    assert "„ella“" in chips and "Šaty" in chips and "Oblíbené" in chips
    assert f'href="/?gt={saty}&amp;fav=1"' in chips  # removing the search keeps the rest
    assert 'href="/?q=ella&amp;fav=1"' in chips
    assert "Zrušit vše" in chips
    assert "active-filters" not in client.get("/").text


def test_split_facet_keeps_most_used_and_selected():
    def entry(i, n, checked=False):
        return {"id": i, "n": n, "checked": checked}

    short = [entry(i, 1) for i in range(library.FACET_TOP + 2)]
    assert library.split_facet(short) == (short, [])
    entries = [entry(i, 1) for i in range(12)]
    entries[9]["n"] = 5  # most used, near the end of the list
    entries[11]["checked"] = True
    top, more = library.split_facet(entries)
    assert [e["id"] for e in top] == [0, 1, 2, 3, 4, 9, 11]  # still in the list's order
    assert [e["id"] for e in more] == [5, 6, 7, 8, 10]


def test_filter_groups_open_when_something_is_selected(client, conn, lib):
    def is_open(html, key):
        return re.search(rf'<details class="facet" data-keep="{key}" (open)?', html)[1] == "open"

    html = client.get("/").text
    assert is_open(html, "gt") and is_open(html, "aud") and not is_open(html, "fab")
    assert is_open(client.get(f"/?fab={tag(conn, 'fabric', 'Len')}").text, "fab")
