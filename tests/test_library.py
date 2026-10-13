"""Library query building (search, facets, sizes, measurement fit, sorting, paging) and
the library page with its htmx partials."""

from __future__ import annotations

import pytest
from starlette.datastructures import QueryParams

from robeward import library, search, sizes
from robeward.db import transaction
from robeward.library import LibraryFilters
from robeward.models import patterns, tags
from robeward.models.editor import PatternChanges, save_pattern

HX = {"HX-Request": "true"}


# --- helpers -------------------------------------------------------------------------------

def tag_id(conn, kind, name):
    with transaction(conn):
        return tags.get_or_create_tag(conn, kind, name)


def system(conn, slug):
    return next(s for s in sizes.list_systems(conn) if s["slug"] == slug)


def size_id(conn, slug, label):
    return next(s["id"] for s in system(conn, slug)["sizes"] if s["label"] == label)


def mtype(conn, slug):
    return next(m["id"] for m in sizes.list_measurement_types(conn) if m["slug"] == slug)


def make(conn, config, name, *, garment=(), audience=(), general=(), size_ids=(),
         chart=None, created=None, **fields) -> int:
    """Create a pattern without files. `chart` = {(size_id, mtype_id): cm}."""
    changes = PatternChanges(
        fields=patterns.PatternFields(name=name, **fields),
        tags={"garment_type": list(garment), "audience": list(audience),
              "general": list(general)},
        size_ids=list(size_ids), chart=dict(chart or {}))
    pid = save_pattern(conn, config, changes)
    if created:
        with transaction(conn):
            conn.execute("UPDATE patterns SET created_at = ?, updated_at = ? WHERE id = ?",
                         (created, created, pid))
    return pid


def ids(conn, **filters) -> list[int]:
    page = library.query(conn, LibraryFilters(**filters))
    return [r["id"] for r in page.patterns]


def idset(conn, **filters) -> set[int]:
    return set(ids(conn, **filters))


# --- search --------------------------------------------------------------------------------

def test_parse_query_terms_and_prefix():
    terms = search.parse_query('Šaty  "wrap" dre')
    assert [t.text for t in terms] == ["saty", "wrap", "dre"]
    assert [t.prefix for t in terms] == [False, False, True]
    assert search.fts_query(terms) == '"saty" "wrap" "dre"*'
    assert all(not t.prefix for t in search.parse_query("dress "))
    assert search.parse_query("  ") == []
    assert search.parse_query('*"()^:-+') == []


@pytest.mark.parametrize("text", [
    '"', '""', "'", "*", "dress*", "a AND", "OR", "NOT dress", "NEAR(a b)", "name:ella",
    "-ella", "^ella", "(ella", "ella)", "{name}: x", "a + b", "\\", "\x00", "ελλα", "東京",
    "x" * 500, " ".join(["w"] * 50), "a_b", "%", "'; DROP TABLE patterns; --",
])
def test_search_input_never_breaks_fts(conn, config, text):
    make(conn, config, "Ella dress")
    # Must not raise sqlite3.OperationalError (FTS5 syntax error) for any input.
    library.query(conn, LibraryFilters(q=text))


def test_search_matches_fields_prefix_and_diacritics(conn, config):
    ella = make(conn, config, "Ella", designer="Named Clothing", fabrics="Linen, viscose")
    saty = make(conn, config, "Letní šaty", notes="Wrap closure")
    assert idset(conn, q="ell") == {ella}
    assert idset(conn, q="ell ") == set()  # complete word, no prefix
    assert idset(conn, q="named lin") == {ella}  # every term must match (AND)
    assert idset(conn, q="named wrap") == set()
    assert idset(conn, q="saty") == {saty}
    assert idset(conn, q="LETNÍ") == {saty}
    assert idset(conn, q="wrap") == {saty}
    assert idset(conn, q='"') == {ella, saty}  # nothing searchable: no restriction


def test_search_matches_tag_names(conn, config):
    pid = make(conn, config, "Ella", garment=["dress"], general=["Summer"])
    make(conn, config, "Other")
    assert idset(conn, q="dress") == {pid}
    assert idset(conn, q="summ") == {pid}


def test_search_matches_vocabulary_in_all_locales(conn, config, monkeypatch):
    real = search.vocab.all_locale_names

    def fake(kind, slug):
        if (kind, slug) == ("garment_type", "dress"):
            return ["Dress", "Šaty"]
        return real(kind, slug)

    monkeypatch.setattr(search.vocab, "all_locale_names", fake)
    dress = make(conn, config, "Ella", garment=["dress"], designer="Named")
    make(conn, config, "Other", designer="Named")
    # The index holds English names only; "šaty" matches through the vocabulary.
    assert idset(conn, q="šaty") == {dress}
    assert idset(conn, q="sat") == {dress}  # prefix while typing
    assert idset(conn, q="saty named") == {dress}
    assert idset(conn, q="sat ") == set()


def test_trashed_patterns_are_not_listed(conn, config):
    pid = make(conn, config, "Ella")
    patterns.trash_pattern(conn, pid)
    assert ids(conn) == [] and ids(conn, q="ella") == []
    assert library.library_is_empty(conn)


# --- facets --------------------------------------------------------------------------------

def test_facets_or_within_and_across(conn, config):
    dress, top, women, kids = (tag_id(conn, "garment_type", "dress"),
                               tag_id(conn, "garment_type", "top"),
                               tag_id(conn, "audience", "women"),
                               tag_id(conn, "audience", "kids"))
    a = make(conn, config, "A", garment=[dress], audience=[women])
    b = make(conn, config, "B", garment=[top], audience=[kids])
    c = make(conn, config, "C", garment=[dress, top], audience=[kids])
    make(conn, config, "D")
    assert idset(conn, garment_types=[dress]) == {a, c}
    assert idset(conn, garment_types=[dress, top]) == {a, b, c}  # OR
    assert idset(conn, audiences=[women, kids]) == {a, b, c}
    assert idset(conn, garment_types=[dress], audiences=[kids]) == {c}  # AND across


def test_general_tags_and(conn, config):
    summer, easy = tag_id(conn, "general", "summer"), tag_id(conn, "general", "easy")
    a = make(conn, config, "A", general=[summer, easy])
    b = make(conn, config, "B", general=[summer])
    assert idset(conn, tags=[summer]) == {a, b}
    assert idset(conn, tags=[summer, easy]) == {a}  # AND


def test_size_filter(conn, config):
    eu36, eu38, eu40 = (size_id(conn, "eu_women", lbl) for lbl in ("36", "38", "40"))
    m = size_id(conn, "letter", "M")
    eu = system(conn, "eu_women")["id"]
    letter = system(conn, "letter")["id"]
    a = make(conn, config, "A", size_ids=[eu36, eu38])
    b = make(conn, config, "B", size_ids=[eu40, m])
    make(conn, config, "C")
    assert idset(conn, size_system=eu) == {a, b}
    assert idset(conn, size_system=letter) == {b}
    assert idset(conn, size_system=eu, sizes=[eu38]) == {a}
    assert idset(conn, size_system=eu, sizes=[eu38, eu40]) == {a, b}  # any of them
    assert idset(conn, sizes=[m]) == {b}
    # Sizes of another system than the chosen one are ignored.
    assert idset(conn, size_system=letter, sizes=[eu38]) == {b}


def test_difficulty_made_favorites(conn, config):
    a = make(conn, config, "A", difficulty=1, is_made=True)
    b = make(conn, config, "B", difficulty=3, is_favorite=True)
    c = make(conn, config, "C", difficulty=5)
    d = make(conn, config, "D")
    assert idset(conn, difficulty_min=2) == {b, c}
    assert idset(conn, difficulty_max=3) == {a, b}
    assert idset(conn, difficulty_min=3, difficulty_max=3) == {b}
    assert idset(conn, made="yes") == {a}
    assert idset(conn, made="no") == {b, c, d}
    assert idset(conn, favorites=True) == {b}


# --- measurement fit -----------------------------------------------------------------------

@pytest.fixture
def charted(conn, config):
    """A: EU 38 (bust 88, waist 70, hip 96), EU 40 (bust 92, waist 74, hip 100).
    B: letter M (bust 94, waist 80). C: sizes but no chart. D: chart with bust only."""
    bust, waist, hip = mtype(conn, "bust"), mtype(conn, "waist"), mtype(conn, "hip")
    eu38, eu40 = size_id(conn, "eu_women", "38"), size_id(conn, "eu_women", "40")
    m = size_id(conn, "letter", "M")
    a = make(conn, config, "A", size_ids=[eu38, eu40], chart={
        (eu38, bust): 88, (eu38, waist): 70, (eu38, hip): 96,
        (eu40, bust): 92, (eu40, waist): 74, (eu40, hip): 100})
    b = make(conn, config, "B", size_ids=[m], chart={(m, bust): 94, (m, waist): 80})
    c = make(conn, config, "C", size_ids=[eu38])
    d = make(conn, config, "D", size_ids=[eu40], chart={(eu40, bust): 92})
    return {"a": a, "b": b, "c": c, "d": d, "bust": bust, "waist": waist, "hip": hip}


def fit(conn, measurements, tol=2.0, **kw):
    return library.query(conn, LibraryFilters(fit=True, measurements=measurements,
                                              tolerance_cm=tol, **kw))


def test_fit_single_and_multiple_measurements(conn, charted):
    c = charted
    page = fit(conn, {c["bust"]: 92})
    assert {r["id"] for r in page.patterns} == {c["a"], c["b"], c["d"]}
    assert page.fits[c["a"]] == ["40"] and page.fits[c["b"]] == ["M"]
    # Every entered measurement has to match the same size.
    page = fit(conn, {c["bust"]: 92, c["waist"]: 74, c["hip"]: 100})
    assert {r["id"] for r in page.patterns} == {c["a"]}
    assert fit(conn, {c["bust"]: 88, c["waist"]: 74}).total == 0  # 38's bust, 40's waist
    # A wide tolerance matches several sizes; they're listed in size order.
    page = fit(conn, {c["bust"]: 90, c["waist"]: 72}, tol=2)
    assert page.fits[c["a"]] == ["38", "40"]


def test_fit_tolerance_edges(conn, charted):
    c = charted
    bust = c["bust"]
    assert c["a"] in idset_fit(conn, {bust: 90.0}, 2.0)  # 88 and 92 are exactly 2 away
    assert c["a"] not in idset_fit(conn, {bust: 90.1}, 0.1)  # 90.0–90.2: neither size
    assert c["a"] in idset_fit(conn, {bust: 92.1}, 0.1)  # 92 is within 0.1 (float edge)
    assert c["a"] in idset_fit(conn, {bust: 87.7}, 0.3)
    assert c["a"] not in idset_fit(conn, {bust: 87.7}, 0.2)
    assert c["a"] in idset_fit(conn, {bust: 92}, 0)  # exact value, zero tolerance
    assert c["a"] not in idset_fit(conn, {bust: 92.5}, 0)


def idset_fit(conn, measurements, tol):
    return {r["id"] for r in fit(conn, measurements, tol).patterns}


def test_fit_patterns_without_chart(conn, charted):
    c = charted
    page = fit(conn, {c["bust"]: 92, c["waist"]: 74})
    # C has no chart, D has no waist: the filter can't judge them.
    assert page.no_chart_count == 2
    listed = library.query(conn, LibraryFilters(fit=True, no_chart=True, measurements={
        c["bust"]: 92, c["waist"]: 74}))
    assert {r["id"] for r in listed.patterns} == {c["c"], c["d"]}
    assert listed.no_chart_count is None and listed.fits == {}
    # With bust only, D is charted (and fits), only C remains.
    assert fit(conn, {c["bust"]: 92}).no_chart_count == 1


def test_fit_inactive_without_checkbox_or_values(conn, charted):
    c = charted
    everything = {c["a"], c["b"], c["c"], c["d"]}
    assert idset(conn, measurements={c["bust"]: 50}) == everything  # fit not enabled
    assert idset(conn, fit=True) == everything  # no values entered
    page = library.query(conn, LibraryFilters(fit=True))
    assert page.no_chart_count is None


def test_fitting_sizes_across_systems(conn, config):
    bust = mtype(conn, "bust")
    eu40, m = size_id(conn, "eu_women", "40"), size_id(conn, "letter", "M")
    pid = make(conn, config, "A", size_ids=[eu40, m], chart={(eu40, bust): 92, (m, bust): 93})
    assert sizes.fitting_sizes(conn, [pid], {bust: 92.5}) == {
        pid: ["EU women 40", "Letter sizes M"]}
    assert sizes.fitting_sizes(conn, [pid], {bust: 80}) == {}
    with pytest.raises(ValueError):
        sizes.fit_subquery({})


def test_fit_combines_with_other_filters(conn, charted):
    c = charted
    eu = system(conn, "eu_women")["id"]
    page = fit(conn, {c["bust"]: 92}, size_system=eu)
    assert {r["id"] for r in page.patterns} == {c["a"], c["d"]}
    assert page.no_chart_count == 1  # C (has EU sizes) but not B (letter only)


# --- sorting & paging ----------------------------------------------------------------------

def test_sorting(conn, config):
    a = make(conn, config, "zebra", designer="Bo", rating=3, fabric_length_max_m=2.5,
             created="2026-01-01T00:00:00+00:00")
    b = make(conn, config, "Šaty", designer=None, rating=None, fabric_length_max_m=None,
             created="2026-03-01T00:00:00+00:00")
    c = make(conn, config, "apple", designer="anna", rating=5, fabric_length_max_m=1.2,
             created="2026-02-01T00:00:00+00:00")
    assert ids(conn) == [b, c, a]  # recently added (default)
    assert ids(conn, sort="name") == [c, b, a]  # locale collation: Š between a and z
    assert ids(conn, sort="designer") == [c, a, b]  # case-insensitive, NULL last
    assert ids(conn, sort="rating") == [c, a, b]
    assert ids(conn, sort="fabric") == [c, a, b]  # least fabric first, NULL last
    with transaction(conn):
        conn.execute("UPDATE patterns SET updated_at = '2026-09-01T00:00:00+00:00' "
                     "WHERE id = ?", (a,))
    assert ids(conn, sort="updated")[0] == a


def test_pagination(conn, config):
    created = [make(conn, config, f"P{i:02d}", created=f"2026-01-01T00:00:{i:02d}+00:00")
               for i in range(5)]
    newest_first = list(reversed(created))
    first = library.query(conn, LibraryFilters(), page_size=2)
    assert [r["id"] for r in first.patterns] == newest_first[:2]
    assert first.total == 5 and first.has_more
    last = library.query(conn, LibraryFilters(page=3), page_size=2)
    assert [r["id"] for r in last.patterns] == newest_first[4:] and not last.has_more
    beyond = library.query(conn, LibraryFilters(page=9), page_size=2)
    assert beyond.patterns == [] and not beyond.has_more


# --- parameters ----------------------------------------------------------------------------

def test_filters_from_params_lenient():
    f = LibraryFilters.from_params(QueryParams(
        "q=ella &gt=3&gt=x&gt=3&aud=-1&tag=5&sys=2&size=7&fit=1&m_4=92,5&m_5=abc&m_x=3"
        "&m_6=0&tol=1.5&dmin=4&dmax=2&made=maybe&fav=1&sort=bogus&page=0"))
    assert f.q == "ella " and f.garment_types == [3] and f.audiences == [] and f.tags == [5]
    assert f.size_system == 2 and f.sizes == [7]
    assert f.fit and f.measurements == {4: 92.5} and f.tolerance_cm == 1.5
    assert (f.difficulty_min, f.difficulty_max) == (2, 4)
    assert f.made is None and f.favorites and f.sort == "added" and f.page == 1
    assert f.active_count == 6 and f.is_filtered
    assert not LibraryFilters().is_filtered
    assert LibraryFilters(q="  ").to_params() == []


def test_filters_params_round_trip():
    f = LibraryFilters(q="dress", garment_types=[1, 2], tags=[9], size_system=3, sizes=[4],
                       fit=True, measurements={5: 92.5, 2: 70}, tolerance_cm=3,
                       difficulty_min=2, made="no", favorites=True, sort="name", page=2)
    params = f.to_params()
    assert ("m_2", "70") in params and ("tol", "3") in params and ("page", "2") in params
    again = LibraryFilters.from_params(QueryParams(params))
    assert again == f
    # Measurements are dropped from links while the fit filter is off.
    assert not any(k.startswith("m_") for k, _ in
                   LibraryFilters(measurements={5: 90}).to_params())


# --- page & partials -----------------------------------------------------------------------

def test_empty_library_page(client):
    r = client.get("/")
    assert r.status_code == 200
    assert "Your pattern library is empty." in r.text and 'href="/patterns/new"' in r.text
    assert 'id="library-form"' in r.text and "css/library.css" in r.text


def test_library_page_cards(client, conn, config):
    bust = mtype(conn, "bust")
    eu40 = size_id(conn, "eu_women", "40")
    pid = make(conn, config, "Ella", designer="Named", garment=["dress"], difficulty=3,
               is_made=True, size_ids=[eu40], chart={(eu40, bust): 92})
    r = client.get("/")
    html = r.text
    for text in ("Ella", "Named", "Dress", "EU women 40", "✓ Made", "Difficulty 3/5",
                 f'action="/patterns/{pid}/favorite"', "1 pattern", 'hx-push-url="true"',
                 'hx-trigger="input changed delay:250ms, search"'):
        assert text in html, text
    assert r.headers["vary"] == "HX-Request"
    # Fit filter: the matching size is shown on the card (decimal comma accepted).
    r = client.get(f"/?fit=1&m_{bust}=92,5")
    assert "Fits size 40" in r.text
    assert 'value="92.5"' in r.text and 'data-from-url="1"' in r.text


def test_htmx_results_partial(client, conn, config):
    make(conn, config, "Ella", is_favorite=True)
    make(conn, config, "Other", is_favorite=True)
    r = client.get("/?q=ell&fav=1", headers=HX)
    assert r.status_code == 200
    assert "<html" not in r.text and 'id="library-form"' not in r.text
    assert "Ella" in r.text and "Other" not in r.text
    assert 'id="lib-filter-count"' in r.text and 'hx-swap-oob="true"' in r.text
    # No results: clear-filters action.
    r = client.get("/?q=nothingmatches", headers=HX)
    assert "No patterns match your search and filters." in r.text
    assert 'href="/"' in r.text
    # Hostile input still renders.
    assert client.get('/?q="NEAR(*', headers=HX).status_code == 200
    # htmx history restore (cache miss) gets the full page.
    r = client.get("/?q=ell", headers={**HX, "HX-History-Restore-Request": "true"})
    assert "<html" in r.text and 'id="library-form"' in r.text


def test_no_chart_counter_and_listing(client, conn, config):
    bust = mtype(conn, "bust")
    eu40 = size_id(conn, "eu_women", "40")
    make(conn, config, "Charted", size_ids=[eu40], chart={(eu40, bust): 92})
    make(conn, config, "Plain")
    r = client.get(f"/?fit=1&m_{bust}=92", headers=HX)
    assert "1 pattern has no size chart for these measurements." in r.text
    assert f"/?fit=1&amp;m_{bust}=92&amp;nochart=1" in r.text
    r = client.get(f"/?fit=1&m_{bust}=92&nochart=1")
    assert "Plain" in r.text and "Charted" not in r.text
    assert 'name="nochart" value="1"' in r.text
    assert f'href="/?fit=1&amp;m_{bust}=92"' in r.text  # back to patterns that fit


def test_infinite_scroll(client, conn, config, monkeypatch):
    monkeypatch.setattr(library, "PAGE_SIZE", 2)
    for i in range(5):
        make(conn, config, f"P{i}", created=f"2026-01-01T00:00:0{i}+00:00")
    r = client.get("/?sort=name")
    assert r.text.count('class="lib-card card"') == 2
    assert 'hx-get="/?sort=name&amp;page=2"' in r.text and 'hx-trigger="revealed"' in r.text
    r = client.get("/?sort=name&page=2", headers=HX)
    assert "<ul" not in r.text and r.text.count('class="lib-card card"') == 2
    assert "P2" in r.text and "P3" in r.text
    assert 'hx-get="/?sort=name&amp;page=3"' in r.text
    r = client.get("/?sort=name&page=3", headers=HX)
    assert "P4" in r.text and "revealed" not in r.text
    # Without JS a later page is a full page with a link back.
    r = client.get("/?sort=name&page=2")
    assert "<html" in r.text and 'href="/?sort=name"' in r.text


def test_sidebar_options(client, conn, config):
    make(conn, config, "Ella", garment=["dress"], general=["Summer"])
    html = client.get("/").text
    dress = tags.find_tag(conn, "garment_type", "dress")["id"]
    skirt = tags.find_tag(conn, "garment_type", "skirt")["id"]
    assert f'name="gt" value="{dress}"' in html
    assert f'name="gt" value="{skirt}"' not in html  # unused garment types are left out
    assert "Summer" in html and 'name="m_' in html and 'name="sys"' in html
    # A selected tag stays visible even when unused.
    html = client.get(f"/?gt={skirt}").text
    assert f'name="gt" value="{skirt}" checked' in html


def test_query_rejects_nothing_on_bad_params(client):
    for qs in ("page=abc", "page=-3", "sys=x&size=y", "m_1=1e999", "tol=-5", "dmin=9",
               "sort=;DROP", "gt=99999999999999999999"):
        assert client.get("/?" + qs).status_code == 200, qs


def test_vocab_tag_ids(conn):
    term = search.parse_query("dres")[0]
    assert tags.find_tag(conn, "garment_type", "dress")["id"] in search.vocab_tag_ids(conn, term)
    assert search.vocab_tag_ids(conn, search.parse_query("dres ")[0]) == []


def test_hidden_vocabulary_not_offered(client, conn, config):
    dress = tag_id(conn, "garment_type", "dress")
    make(conn, config, "Ella", garment=[dress])
    neck = mtype(conn, "neck")
    letter = system(conn, "letter")["id"]
    with transaction(conn):
        conn.execute("UPDATE tags SET is_hidden = 1 WHERE id = ?", (dress,))
        conn.execute("UPDATE measurement_types SET is_hidden = 1 WHERE id = ?", (neck,))
        conn.execute("UPDATE size_systems SET is_hidden = 1 WHERE id = ?", (letter,))
    html = client.get("/").text
    assert f'name="gt" value="{dress}"' not in html
    assert f'name="m_{neck}"' not in html
    assert "Letter sizes" not in html
    assert "Ella" in html  # the pattern keeps its hidden garment type
