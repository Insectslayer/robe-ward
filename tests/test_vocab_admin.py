import pytest

from robeward import search
from robeward.models import NotFound, ValidationError, patterns, vocab_admin
from robeward.models import sizes as sizes_model
from robeward.models import tags as tags_model
from tests.helpers import create_pattern


def _find(conn, q):
    expr = search.match_expression(q)
    return sorted(r[0] for r in conn.execute(
        "SELECT rowid FROM patterns_fts WHERE patterns_fts MATCH ?", (expr,)))


def _tag_id(conn, kind, name):
    return tags_model.find_by_name(conn, kind, name)["id"]


def _updated(conn, pid):
    return conn.execute("SELECT updated_at FROM patterns WHERE id = ?", (pid,)).fetchone()[0]


def _size_id(conn, kind, label):
    return conn.execute("SELECT id FROM sizes WHERE kind = ? AND label = ?",
                        (kind, label)).fetchone()[0]


def _labels(conn, pid):
    return [s["label"] for g in sizes_model.sizes_for_pattern(conn, pid) for s in g["sizes"]]


def test_list_tags_usage_includes_trash(conn, config):
    a = create_pattern(conn, config, "A", tags={"garment_type": ["Šaty"]})
    create_pattern(conn, config, "B", tags={"garment_type": ["Šaty", "Top"]})
    patterns.trash(conn, a)
    rows = {t["name"]: t for t in vocab_admin.list_tags(conn, "garment_type")}
    assert rows["Šaty"]["usage"] == 2 and rows["Top"]["usage"] == 1
    assert rows["Šaty"]["builtin"] and rows["Sukně"]["usage"] == 0
    with pytest.raises(ValueError):
        vocab_admin.list_tags(conn, "nope")


def test_create_tag_unique_case_and_diacritics(conn):
    tid = vocab_admin.create_tag(conn, "general", "  Léto ", "green")
    tag = tags_model.get_tag(conn, tid)
    assert tag["name"] == "Léto" and tag["color"] == "green" and tag["slug"] is None
    for name in ("leto", "LÉTO"):
        with pytest.raises(ValidationError) as err:
            vocab_admin.create_tag(conn, "general", name)
        assert "name" in err.value.errors
    with pytest.raises(ValidationError):
        vocab_admin.create_tag(conn, "garment_type", "saty")
    with pytest.raises(ValidationError):
        vocab_admin.create_tag(conn, "general", " ")
    with pytest.raises(ValidationError) as err:
        vocab_admin.create_tag(conn, "general", "Zima", "fuchsia")
    assert "color" in err.value.errors


def test_rename_tag_reindexes_without_touching_updated_at(conn, config):
    pid = create_pattern(conn, config, "Ella", tags={"general": ["léto"]})
    other = create_pattern(conn, config, "Other")
    before = _updated(conn, pid)
    tid = _tag_id(conn, "general", "léto")
    vocab_admin.rename_tag(conn, tid, "Prázdniny")
    assert _find(conn, "prazdniny") == [pid]
    assert _find(conn, "leto") == []
    assert _updated(conn, pid) == before
    assert other not in _find(conn, "prazdniny")
    # Case-only rename of itself is fine; another tag's name is not.
    vocab_admin.rename_tag(conn, tid, "prázdniny")
    vocab_admin.create_tag(conn, "general", "Zima")
    with pytest.raises(ValidationError):
        vocab_admin.rename_tag(conn, tid, "zima")
    # Built-ins can be renamed.
    dress = _tag_id(conn, "garment_type", "Šaty")
    vocab_admin.rename_tag(conn, dress, "Šatičky")
    assert tags_model.get_tag(conn, dress)["slug"] == "dress"
    with pytest.raises(NotFound):
        vocab_admin.rename_tag(conn, 99999, "x")


def test_color_and_hidden(conn):
    tid = _tag_id(conn, "fabric", "Len")
    vocab_admin.set_tag_color(conn, tid, "blue")
    assert tags_model.get_tag(conn, tid)["color"] == "blue"
    vocab_admin.set_tag_color(conn, tid, "")
    assert tags_model.get_tag(conn, tid)["color"] is None
    vocab_admin.set_tag_hidden(conn, tid, True)
    assert "Len" not in [t["name"] for t in tags_model.list_tags(conn, "fabric")]
    vocab_admin.set_tag_hidden(conn, tid, False)
    assert "Len" in [t["name"] for t in tags_model.list_tags(conn, "fabric")]


def test_move_tag(conn):
    names = [t["name"] for t in vocab_admin.list_tags(conn, "audience")]
    assert names[:2] == ["Ženy", "Muži"]
    men = _tag_id(conn, "audience", "Muži")
    assert vocab_admin.move_tag(conn, men, "up")
    assert [t["name"] for t in vocab_admin.list_tags(conn, "audience")][:2] == ["Muži", "Ženy"]
    assert not vocab_admin.move_tag(conn, men, "up")
    last = vocab_admin.list_tags(conn, "audience")[-1]["id"]
    assert not vocab_admin.move_tag(conn, last, "down")
    assert vocab_admin.move_tag(conn, men, "down")
    assert [t["name"] for t in vocab_admin.list_tags(conn, "audience")][:2] == ["Ženy", "Muži"]


def test_delete_tag(conn, config):
    pid = create_pattern(conn, config, "Ella", tags={"general": ["léto"],
                                                     "garment_type": ["Šaty"]})
    before = _updated(conn, pid)
    tid = _tag_id(conn, "general", "léto")
    assert vocab_admin.delete_tag(conn, tid) == [pid]
    assert tags_model.get_tag(conn, tid) is None
    assert _find(conn, "leto") == [] and _find(conn, "saty") == [pid]
    assert _updated(conn, pid) == before
    with pytest.raises(ValidationError) as err:
        vocab_admin.delete_tag(conn, _tag_id(conn, "garment_type", "Šaty"))
    assert "delete" in err.value.errors


def test_merge_user_tag(conn, config):
    a = create_pattern(conn, config, "A", tags={"general": ["léto"]})
    b = create_pattern(conn, config, "B", tags={"general": ["léto", "prázdniny"]})
    source = _tag_id(conn, "general", "prázdniny")
    target = _tag_id(conn, "general", "léto")
    # b has both: no duplicate link; a untouched.
    assert vocab_admin.merge_tag(conn, source, target) == [b]
    assert tags_model.get_tag(conn, source) is None
    assert _find(conn, "prazdniny") == []
    assert sorted(_find(conn, "leto")) == [a, b]
    with pytest.raises(ValidationError):
        vocab_admin.merge_tag(conn, target, target)


def test_merge_builtin_source_is_hidden(conn, config):
    pid = create_pattern(conn, config, "Ella", tags={"fabric": ["Úplet"]})
    jersey = _tag_id(conn, "fabric", "Úplet")
    target = vocab_admin.create_tag(conn, "fabric", "Žerzej")
    assert vocab_admin.merge_tag(conn, jersey, target) == [pid]
    tag = tags_model.get_tag(conn, jersey)
    assert tag["is_hidden"] == 1
    assert [t["id"] for t in tags_model.tags_by_kind_for_pattern(conn, pid)["fabric"]] == [target]
    assert _find(conn, "zerzej") == [pid] and _find(conn, "uplet") == []
    with pytest.raises(ValidationError) as err:
        vocab_admin.merge_tag(conn, target, _tag_id(conn, "garment_type", "Šaty"))
    assert "target" in err.value.errors


def test_list_systems(conn, config):
    a = create_pattern(conn, config, "A", sizes={"EU": ["36", "38"]})
    create_pattern(conn, config, "B", sizes={"EU": ["38"]})
    patterns.trash(conn, a)
    systems = {s["kind"]: s for s in vocab_admin.list_systems(conn)}
    eu = systems["EU"]
    assert eu["usage"] == 2 and not eu["mixed"] and eu["color"] is None
    usage = {s["label"]: s["usage"] for s in eu["sizes"]}
    assert usage["36"] == 1 and usage["38"] == 2 and usage["40"] == 0


def test_add_sizes(conn):
    vocab_admin.set_system_color(conn, "EU", "teal")
    new = vocab_admin.add_sizes(conn, "eu", "68, 70, 30, 68")
    systems = {s["kind"]: s for s in vocab_admin.list_systems(conn)}
    labels = [s["label"] for s in systems["EU"]["sizes"]]
    assert labels[-2:] == ["68", "70"] and len(new) == 2
    assert systems["EU"]["color"] == "teal"
    with pytest.raises(ValidationError):
        vocab_admin.add_sizes(conn, "EU", "30, 32")
    with pytest.raises(ValidationError):
        vocab_admin.add_sizes(conn, "EU", " , ")
    ids = vocab_admin.add_sizes(conn, "Named", "0, 2, 4")
    named = {s["kind"]: s for s in vocab_admin.list_systems(conn)}["Named"]
    assert [s["id"] for s in named["sizes"]] == ids
    assert [s["label"] for s in named["sizes"]] == ["0", "2", "4"]


def test_rename_system(conn, config):
    pid = create_pattern(conn, config, "Ella", sizes={"UK": ["8", "10"]})
    before = _updated(conn, pid)
    vocab_admin.rename_system(conn, "UK", "Britské")
    assert [g["kind"] for g in sizes_model.sizes_for_pattern(conn, pid)] == ["Britské"]
    assert _updated(conn, pid) == before
    assert conn.execute("SELECT count(*) FROM sizes WHERE kind = 'UK'").fetchone()[0] == 0
    with pytest.raises(ValidationError):
        vocab_admin.rename_system(conn, "Britské", "eu")
    vocab_admin.rename_system(conn, "Britské", "BRITSKÉ")  # case-only change of itself
    with pytest.raises(NotFound):
        vocab_admin.rename_system(conn, "Nope", "X")


def test_system_color_and_size_ops(conn, config):
    vocab_admin.set_system_color(conn, "US", "pink")
    us = {s["kind"]: s for s in vocab_admin.list_systems(conn)}["US"]
    assert us["color"] == "pink"
    first = us["sizes"][0]["id"]
    vocab_admin.set_size_color(conn, first, None)
    assert {s["kind"]: s for s in vocab_admin.list_systems(conn)}["US"]["mixed"]
    vocab_admin.set_size_hidden(conn, first, True)
    assert first not in [s["id"] for g in vocab_admin.sizes_model.systems(conn)
                         for s in g["sizes"]]
    assert vocab_admin.move_size(conn, first, "down")
    labels = [s["label"] for s in {s["kind"]: s for s in
                                   vocab_admin.list_systems(conn)}["US"]["sizes"]]
    assert labels[:2] == ["0", "00"]
    assert not vocab_admin.move_size(conn, us["sizes"][-1]["id"], "down")


def test_rename_and_delete_size(conn, config):
    pid = create_pattern(conn, config, "Ella", sizes={"EU": ["40", "42"]})
    before = _updated(conn, pid)
    size = _size_id(conn, "EU", "40")
    vocab_admin.rename_size(conn, size, "40/41")
    assert _labels(conn, pid) == ["40/41", "42"]
    with pytest.raises(ValidationError):
        vocab_admin.rename_size(conn, size, "42")
    assert vocab_admin.delete_size(conn, size) == [pid]
    assert _labels(conn, pid) == ["42"]
    assert _updated(conn, pid) == before
    # A system disappears with its last size.
    ids = vocab_admin.add_sizes(conn, "Solo", "Jediná")
    vocab_admin.delete_size(conn, ids[0])
    assert "Solo" not in [s["kind"] for s in vocab_admin.list_systems(conn)]
