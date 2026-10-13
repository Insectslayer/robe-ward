"""Vocabulary management (models.vocab_admin) and trash purging (models.patterns)."""

from datetime import UTC, datetime, timedelta

import pytest

from robeward import maintenance, search, sizes, storage
from robeward.db import transaction
from robeward.models import NotFound, ValidationError
from robeward.models import patterns as pm
from robeward.models import tags as tm
from robeward.models import vocab_admin as va


def make_pattern(conn, name="P", tag_ids=(), size_ids=(), chart=None):
    with transaction(conn):
        pid = pm.create_pattern(conn, pm.PatternFields(name=name))
        conn.executemany("INSERT INTO pattern_tags (pattern_id, tag_id) VALUES (?, ?)",
                         [(pid, t) for t in tag_ids])
        sizes.set_pattern_sizes(conn, pid, size_ids)
        if chart:
            sizes.set_chart(conn, pid, chart)
        search.index_pattern(conn, pid)
    return pid


def builtin(conn, table, slug, kind=None):
    sql = f"SELECT id FROM {table} WHERE slug = ?" + (" AND kind = ?" if kind else "")
    return conn.execute(sql, (slug, kind) if kind else (slug,)).fetchone()[0]


def fts_ids(conn, query):
    return {r[0] for r in conn.execute(
        "SELECT rowid FROM patterns_fts WHERE patterns_fts MATCH ?", (query,))}


def eu_sizes(conn):
    system = next(s for s in sizes.list_systems(conn) if s["slug"] == "eu_women")
    return system["id"], {s["label"]: s["id"] for s in system["sizes"]}


# --- listing & usage ----------------------------------------------------------------------

def test_list_entries_usage_and_builtin_flags(conn):
    dress = builtin(conn, "tags", "dress", "garment_type")
    make_pattern(conn, "A", [dress])
    make_pattern(conn, "B", [dress])
    entries = va.list_entries(conn, "garment_type")
    e = next(x for x in entries if x["id"] == dress)
    assert e["usage"] == 2 and e["is_builtin"] and e["display_name"] == "Dress"
    assert e["default_name"] == "Dress"
    assert [x["sort_order"] for x in entries] == sorted(x["sort_order"] for x in entries)
    with pytest.raises(NotFound):
        va.get_entry(conn, "audience", dress)  # wrong kind
    systems = va.list_entries(conn, "size_system")
    assert all("sizes" in s for s in systems)


def test_size_system_and_measurement_usage(conn):
    system_id, eu = eu_sizes(conn)
    bust = builtin(conn, "measurement_types", "bust")
    make_pattern(conn, "A", size_ids=[eu["36"], eu["38"]], chart={(eu["36"], bust): 84.0})
    assert va.usage_counts(conn, "size_system")[system_id] == 1
    assert va.usage_counts(conn, "measurement_type")[bust] == 1
    assert va.size_usage_counts(conn, system_id) == {eu["36"]: 1, eu["38"]: 1}


# --- create & name uniqueness ------------------------------------------------------------

def test_create_and_uniqueness_against_builtin_names(conn):
    tag_id = va.create_entry(conn, "general", "  Summer   wear ")
    assert tm.get_tag(conn, tag_id)["name"] == "Summer wear"
    with pytest.raises(ValidationError):
        va.create_entry(conn, "general", "summer WEAR")
    with pytest.raises(ValidationError):  # built-in display name
        va.create_entry(conn, "garment_type", "dress")
    with pytest.raises(ValidationError):  # diacritics ignored
        va.create_entry(conn, "garment_type", "Dréss")
    with pytest.raises(ValidationError):
        va.create_entry(conn, "measurement_type", "Waist")
    with pytest.raises(ValidationError):
        va.create_entry(conn, "size_system", "eu women", ["1"])
    with pytest.raises(ValidationError):
        va.create_entry(conn, "general", "   ")
    with pytest.raises(ValidationError):
        va.create_entry(conn, "general", "x" * 61)
    # Same name in another vocabulary is fine.
    va.create_entry(conn, "audience", "Summer wear")
    mid = va.create_entry(conn, "measurement_type", "Biceps")
    assert sizes.list_measurement_types(conn)[-1]["id"] == mid


def test_create_size_system_needs_sizes(conn):
    with pytest.raises(ValidationError) as exc:
        va.create_entry(conn, "size_system", "Named", [])
    assert exc.value.field == "sizes"
    with pytest.raises(ValidationError):
        va.create_entry(conn, "size_system", "Named", ["0", "0"])
    sid = va.create_entry(conn, "size_system", "Named", ["0", "2", "4"])
    assert [s["label"] for s in va.get_entry(conn, "size_system", sid)["sizes"]] == ["0", "2", "4"]


# --- rename / reset -----------------------------------------------------------------------

def test_rename_builtin_and_reset(conn):
    dress = builtin(conn, "tags", "dress", "garment_type")
    pid = make_pattern(conn, "Ella", [dress])
    assert fts_ids(conn, "dress") == {pid}
    va.rename_entry(conn, "garment_type", dress, "Frock")
    e = va.get_entry(conn, "garment_type", dress)
    assert e["name"] == "Frock" and e["display_name"] == "Frock" and e["default_name"] == "Dress"
    assert fts_ids(conn, "frock") == {pid} and fts_ids(conn, "dress") == set()
    # The pattern's version isn't bumped.
    assert pm.get_pattern(conn, pid)["updated_at"] == pm.get_pattern(conn, pid)["created_at"]
    va.reset_name(conn, "garment_type", dress)
    assert va.get_entry(conn, "garment_type", dress)["name"] is None
    assert fts_ids(conn, "dress") == {pid}
    # Renaming to the default name clears the override too.
    va.rename_entry(conn, "garment_type", dress, "Frock")
    va.rename_entry(conn, "garment_type", dress, "Dress")
    assert va.get_entry(conn, "garment_type", dress)["name"] is None


def test_rename_collisions(conn):
    skirt = builtin(conn, "tags", "skirt", "garment_type")
    with pytest.raises(ValidationError):
        va.rename_entry(conn, "garment_type", skirt, "DRESS")
    user = va.create_entry(conn, "garment_type", "Gown")
    with pytest.raises(ValidationError):
        va.rename_entry(conn, "garment_type", user, "skirt")
    va.rename_entry(conn, "garment_type", user, "gown")  # own name, different case
    assert va.get_entry(conn, "garment_type", user)["name"] == "gown"
    with pytest.raises(ValidationError):
        va.reset_name(conn, "garment_type", user)  # user entries have no default


def test_reset_blocked_when_default_name_taken(conn):
    dress = builtin(conn, "tags", "dress", "garment_type")
    va.rename_entry(conn, "garment_type", dress, "Frock")
    other = va.create_entry(conn, "garment_type", "Dress")  # allowed: built-in is renamed
    with pytest.raises(ValidationError):
        va.reset_name(conn, "garment_type", dress)
    va.delete_entry(conn, "garment_type", other)
    va.reset_name(conn, "garment_type", dress)


# --- hide ---------------------------------------------------------------------------------

def test_hidden_entries_leave_pickers_but_stay_on_patterns(conn):
    dress = builtin(conn, "tags", "dress", "garment_type")
    pid = make_pattern(conn, "Ella", [dress])
    va.set_hidden(conn, "garment_type", dress, True)
    assert dress not in [t["id"] for t in tm.list_tags(conn, "garment_type")]
    assert dress not in [t["id"] for t in tm.suggest_tags(conn, "garment_type", "dre")]
    assert [t["id"] for t in tm.pattern_tags(conn, pid)["garment_type"]] == [dress]
    assert fts_ids(conn, "dress") == {pid}
    letter = builtin(conn, "size_systems", "letter")
    va.set_hidden(conn, "size_system", letter, True)
    assert letter not in [s["id"] for s in sizes.list_systems(conn)]
    neck = builtin(conn, "measurement_types", "neck")
    va.set_hidden(conn, "measurement_type", neck, True)
    assert neck not in [m["id"] for m in sizes.list_measurement_types(conn)]
    va.set_hidden(conn, "garment_type", dress, False)
    assert dress in [t["id"] for t in tm.list_tags(conn, "garment_type")]


# --- reorder ------------------------------------------------------------------------------

def test_move_entry(conn):
    ids = [e["id"] for e in va.list_entries(conn, "audience")]
    va.move_entry(conn, "audience", ids[1], -1)
    assert [e["id"] for e in va.list_entries(conn, "audience")][:2] == [ids[1], ids[0]]
    va.move_entry(conn, "audience", ids[1], -1)  # already first: no-op
    assert [e["id"] for e in va.list_entries(conn, "audience")][:2] == [ids[1], ids[0]]
    va.move_entry(conn, "audience", ids[-1], 1)  # already last
    va.move_entry(conn, "audience", ids[1], 1)
    assert [e["id"] for e in va.list_entries(conn, "audience")] == ids
    assert [t["id"] for t in tm.list_tags(conn, "audience")] == ids


# --- delete -------------------------------------------------------------------------------

def test_delete_user_tag_reindexes(conn):
    tag = va.create_entry(conn, "general", "Linen")
    pid = make_pattern(conn, "Ella", [tag])
    assert fts_ids(conn, "linen") == {pid}
    assert va.delete_entry(conn, "general", tag) == 1
    assert tm.pattern_tags(conn, pid)["general"] == []
    assert fts_ids(conn, "linen") == set()
    with pytest.raises(ValidationError):
        va.delete_entry(conn, "garment_type", builtin(conn, "tags", "dress", "garment_type"))


def test_delete_user_size_system_and_measurement(conn):
    sid = va.create_entry(conn, "size_system", "Named", ["0", "2"])
    size_ids = [s["id"] for s in va.get_entry(conn, "size_system", sid)["sizes"]]
    biceps = va.create_entry(conn, "measurement_type", "Biceps")
    bust = builtin(conn, "measurement_types", "bust")
    pid = make_pattern(conn, "A", size_ids=size_ids,
                       chart={(size_ids[0], biceps): 30.0, (size_ids[0], bust): 80.0})
    assert va.delete_entry(conn, "measurement_type", biceps) == 1
    assert sizes.get_chart(conn, pid) == {(size_ids[0], bust): 80.0}
    assert va.delete_entry(conn, "size_system", sid) == 1
    assert sizes.pattern_size_ids(conn, pid) == [] and sizes.get_chart(conn, pid) == {}


# --- merge --------------------------------------------------------------------------------

def test_merge_tags_without_duplicates(conn):
    dress = builtin(conn, "tags", "dress", "garment_type")
    gown = va.create_entry(conn, "garment_type", "Gown")
    both = make_pattern(conn, "Both", [dress, gown])
    only = make_pattern(conn, "Solo", [gown])
    assert va.merge_entries(conn, "garment_type", gown, dress) == 2
    assert tm.get_tag(conn, gown) is None
    for pid in (both, only):
        assert [t["id"] for t in tm.pattern_tags(conn, pid)["garment_type"]] == [dress]
    assert fts_ids(conn, "gown") == set() and fts_ids(conn, "dress") == {both, only}


def test_merge_builtin_source_is_hidden(conn):
    dress = builtin(conn, "tags", "dress", "garment_type")
    gown = va.create_entry(conn, "garment_type", "Gown")
    pid = make_pattern(conn, "Ella", [dress])
    va.merge_entries(conn, "garment_type", dress, gown)
    e = va.get_entry(conn, "garment_type", dress)
    assert e["is_hidden"] and e["usage"] == 0
    assert [t["id"] for t in tm.pattern_tags(conn, pid)["garment_type"]] == [gown]


def test_merge_validation(conn):
    dress = builtin(conn, "tags", "dress", "garment_type")
    women = builtin(conn, "tags", "women", "audience")
    with pytest.raises(ValidationError):
        va.merge_entries(conn, "garment_type", dress, dress)
    with pytest.raises(NotFound):
        va.merge_entries(conn, "garment_type", dress, women)  # other kind
    with pytest.raises(ValidationError):
        letter = builtin(conn, "size_systems", "letter")
        va.merge_entries(conn, "size_system", letter, builtin(conn, "size_systems", "eu_men"))


def test_merge_measurement_types_with_colliding_chart_rows(conn):
    _, eu = eu_sizes(conn)
    bust = builtin(conn, "measurement_types", "bust")
    chest = va.create_entry(conn, "measurement_type", "Chest")
    pid = make_pattern(conn, "A", size_ids=[eu["36"], eu["38"]],
                       chart={(eu["36"], bust): 84.0, (eu["36"], chest): 85.0,
                              (eu["38"], chest): 88.0})
    assert va.merge_entries(conn, "measurement_type", chest, bust) == 1
    # Target value kept on collision, the other row re-pointed.
    assert sizes.get_chart(conn, pid) == {(eu["36"], bust): 84.0, (eu["38"], bust): 88.0}
    with pytest.raises(NotFound):
        va.get_entry(conn, "measurement_type", chest)


# --- sizes of a system --------------------------------------------------------------------

def test_add_rename_move_sizes(conn):
    sid = va.create_entry(conn, "size_system", "Named", ["0", "2"])
    new_ids = va.add_sizes(conn, sid, ["4", "6"])
    labels = lambda: [s["label"] for s in va.get_entry(conn, "size_system", sid)["sizes"]]  # noqa: E731
    assert labels() == ["0", "2", "4", "6"]
    with pytest.raises(ValidationError):
        va.add_sizes(conn, sid, ["2"])
    with pytest.raises(ValidationError):
        va.add_sizes(conn, sid, [])
    va.rename_size(conn, sid, new_ids[1], "6T")
    with pytest.raises(ValidationError):
        va.rename_size(conn, sid, new_ids[1], "0")
    va.move_size(conn, sid, new_ids[1], -1)
    assert labels() == ["0", "2", "6T", "4"]
    with pytest.raises(NotFound):
        va.rename_size(conn, builtin(conn, "size_systems", "letter"), new_ids[0], "x")


def test_delete_size_cascades(conn):
    system_id, eu = eu_sizes(conn)
    bust = builtin(conn, "measurement_types", "bust")
    pid = make_pattern(conn, "A", size_ids=[eu["36"], eu["38"]],
                       chart={(eu["36"], bust): 84.0, (eu["38"], bust): 88.0})
    assert va.delete_size(conn, system_id, eu["36"]) == 1
    assert sizes.pattern_size_ids(conn, pid) == [eu["38"]]
    assert sizes.get_chart(conn, pid) == {(eu["38"], bust): 88.0}
    sid = va.create_entry(conn, "size_system", "One", ["OS"])
    only = va.get_entry(conn, "size_system", sid)["sizes"][0]["id"]
    with pytest.raises(ValidationError):
        va.delete_size(conn, sid, only)


# --- trash ----------------------------------------------------------------------------------

def _with_files(conn, config, name="P"):
    pid = make_pattern(conn, name)
    with transaction(conn):
        fid = conn.execute(
            "INSERT INTO pattern_files (pattern_id, original_filename, stored_path, sha256, "
            "size_bytes, page_count, added_at) VALUES (?, 'a.pdf', ?, 'x', 1, 1, 'now')",
            (pid, f"{pid}/files/1-a.pdf")).lastrowid
    path = storage.pattern_files_dir(config, pid) / "1-a.pdf"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"%PDF-")
    thumb = storage.thumb_path(config, fid, 1, 200)
    thumb.parent.mkdir(parents=True, exist_ok=True)
    thumb.write_bytes(b"x")
    return pid, fid


def test_purge_removes_rows_and_files(conn, config):
    pid, fid = _with_files(conn, config)
    pm.trash_pattern(conn, pid)
    assert pm.get_pattern(conn, pid) is None
    assert pm.get_pattern(conn, pid, include_deleted=True) is not None
    pm.purge_pattern(conn, config, pid)
    assert pm.get_pattern(conn, pid, include_deleted=True) is None
    assert conn.execute("SELECT count(*) FROM pattern_files").fetchone()[0] == 0
    assert not storage.pattern_dir(config, pid).exists()
    assert not storage.thumbs_dir(config, fid).exists()


def test_purge_trash_retention(conn, config):
    old, _ = _with_files(conn, config, "Old")
    recent, _ = _with_files(conn, config, "Recent")
    active = make_pattern(conn, "Active")
    for pid in (old, recent):
        pm.trash_pattern(conn, pid)
    long_ago = (datetime.now(UTC) - timedelta(days=40)).isoformat(timespec="seconds")
    with transaction(conn):
        conn.execute("UPDATE patterns SET deleted_at = ? WHERE id = ?", (long_ago, old))
    config.trash_retention_days = 0
    assert maintenance.purge_old_trash(config) == 0
    config.trash_retention_days = 30
    maintenance.on_startup(config)
    remaining = {r[0] for r in conn.execute("SELECT id FROM patterns")}
    assert remaining == {recent, active}
    assert not storage.pattern_dir(config, old).exists()
    assert storage.pattern_dir(config, recent).exists()
    assert pm.purge_trash(conn, config) == 1
    assert {r[0] for r in conn.execute("SELECT id FROM patterns")} == {active}
