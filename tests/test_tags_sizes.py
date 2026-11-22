import pytest

from robeward.models import ValidationError
from robeward.models import sizes as sizes_model
from robeward.models import tags as tags_model
from tests.helpers import create_pattern


def test_list_and_find_tags(conn):
    names = [t["name"] for t in tags_model.list_tags(conn, "audience")]
    assert names[:3] == ["Ženy", "Muži", "Unisex"]
    dress = tags_model.find_by_name(conn, "garment_type", "saty")
    assert dress["slug"] == "dress"
    assert tags_model.name_taken(conn, "garment_type", "ŠATY")
    assert not tags_model.name_taken(conn, "garment_type", "šaty", exclude_id=dress["id"])
    assert not tags_model.name_taken(conn, "fabric", "šaty")
    with pytest.raises(ValueError):
        tags_model.list_tags(conn, "nope")


def test_find_or_create(conn):
    assert tags_model.find_or_create(conn, "garment_type", " šATY ") == \
        tags_model.find_by_name(conn, "garment_type", "Šaty")["id"]
    assert tags_model.find_or_create(conn, "fabric", "jersey") == \
        tags_model.find_by_name(conn, "fabric", "Úplet")["id"]
    new = tags_model.find_or_create(conn, "general", "Léto  2026")
    tag = tags_model.get_tag(conn, new)
    assert tag["name"] == "Léto 2026" and tag["slug"] is None
    assert tags_model.find_or_create(conn, "general", "leto 2026") == new
    second = tags_model.get_tag(conn, tags_model.find_or_create(conn, "general", "Zima"))
    assert second["sort_order"] > tag["sort_order"]
    with pytest.raises(ValidationError):
        tags_model.find_or_create(conn, "general", "  ")


def test_hidden_tags(conn):
    conn.execute("UPDATE tags SET is_hidden = 1 WHERE slug = 'men'")
    assert "Muži" not in [t["name"] for t in tags_model.list_tags(conn, "audience")]
    assert "Muži" in [t["name"] for t in tags_model.list_tags(conn, "audience", True)]


def test_tags_for_pattern(conn, config):
    pid = create_pattern(conn, config, tags={"garment_type": ["Šaty", "Top"],
                                             "general": ["léto"]})
    conn.execute("UPDATE tags SET color_id = (SELECT id FROM colors WHERE slug = 'red') "
                 "WHERE slug = 'top'")
    grouped = tags_model.tags_by_kind_for_pattern(conn, pid)
    assert [t["name"] for t in grouped["garment_type"]] == ["Šaty", "Top"]
    assert grouped["garment_type"][1]["color"] == "red"
    assert grouped["audience"] == [] and [t["name"] for t in grouped["general"]] == ["léto"]
    many = tags_model.tags_by_kind_for_patterns(conn, [pid, 999])
    assert many[pid] == grouped and many[999]["general"] == []


def test_systems(conn):
    systems = sizes_model.systems(conn)
    assert [s["kind"] for s in systems] == ["Dětské", "EU", "Mezinárodní", "UK", "US"]
    eu = systems[1]["sizes"]
    assert eu[0]["label"] == "30" and eu[0]["position"] == 1 and eu[2]["position"] == 3


def test_create_system(conn):
    ids = sizes_model.create_system(conn, "Named", sizes_model.parse_labels("0, 2, ,4, 2"))
    assert len(ids) == 3
    named = next(s for s in sizes_model.systems(conn) if s["kind"] == "Named")
    assert [s["label"] for s in named["sizes"]] == ["0", "2", "4"]
    with pytest.raises(ValidationError) as info:
        sizes_model.create_system(conn, "named", ["1"])
    assert "už existuje" in info.value.errors["kind"]
    with pytest.raises(ValidationError) as info:
        sizes_model.create_system(conn, "", [])
    assert set(info.value.errors) == {"kind", "labels"}


def test_sizes_for_pattern_and_summary(conn, config):
    pid = create_pattern(conn, config, sizes={
        "EU": ["34", "38", "40", "42"], "Mezinárodní": ["XS", "S", "M", "L"], "US": ["00", "0"]})
    groups = sizes_model.sizes_for_pattern(conn, pid)
    assert [g["kind"] for g in groups] == ["EU", "Mezinárodní", "US"]
    assert sizes_model.summary(groups) == "EU 34, 38–42, XS–L, US 00–0"
    assert sizes_model.sizes_for_patterns(conn, [pid])[pid] == groups


@pytest.mark.parametrize(
    ("positions", "expected"),
    [([1], "EU 1"), ([1, 2], "EU 1–2"), ([1, 3, 5, 6, 7], "EU 1, 3, 5–7"), ([], "")],
)
def test_summary_runs(positions, expected):
    sizes = [{"label": str(p), "position": p} for p in positions]
    assert sizes_model.summary([{"kind": "EU", "sizes": sizes}]) == expected
