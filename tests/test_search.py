import pytest

from robeward import search
from robeward.models import patterns
from robeward.models import sizes as sizes_model
from tests.helpers import create_pattern


def find(conn, query):
    expr = search.match_expression(query)
    if expr is None:
        return []
    return sorted(r[0] for r in conn.execute(
        "SELECT rowid FROM patterns_fts WHERE patterns_fts MATCH ?", (expr,)))


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("šaty", '"šaty"*'),
        ("  EU 40 ", '"EU"* "40"*'),
        ('"unbalanced', '"unbalanced"*'),
        ("a* OR -b NEAR(c) col:d", '"a"* "OR"* "b"* "NEAR"* "c"* "col"* "d"*'),
        ("snake_case", '"snake"* "case"*'),
        ("", None),
        ('"*-:()', None),
        (None, None),
    ],
)
def test_match_expression(query, expected):
    assert search.match_expression(query) == expected


def test_odd_queries_never_raise(conn, config):
    create_pattern(conn, config, "Ella")
    for query in ['"', "*", "-", ":", "AND", "NOT x", "x OR", "(", "^a", "a'b", "ž*ž"]:
        find(conn, query)


def test_index_content(conn, config):
    pid = create_pattern(conn, config, "Šaty Ella", fabric_notes="viskóza 2,4 m",
                         hardware="zip", notes="prodloužit",
                         tags={"garment_type": ["Šaty"], "general": ["léto"]},
                         sizes={"EU": ["38", "40"], "Mezinárodní": ["M"]})
    sizes_model.create_system(conn, "Named", ["38", "40"])
    other = create_pattern(conn, config, "Kalle", sizes={"Named": ["40"]})
    assert find(conn, "saty") == [pid]  # diacritics removed
    assert find(conn, "visk") == [pid]  # prefix
    assert find(conn, "prodl") == [pid]
    assert find(conn, "leto") == [pid]
    assert find(conn, "40") == [pid, other]
    assert find(conn, "EU 40") == [pid]
    assert find(conn, "Mezinárodní M") == [pid]
    assert find(conn, "ella zip") == [pid]
    assert search.size_labels(conn, pid) == "EU 38 40 Mezinárodní M"


def test_index_follows_changes(conn, config):
    pid = create_pattern(conn, config, "Ella")
    patterns.set_notes(conn, pid, "zúžit pas", None)
    assert find(conn, "zuzit") == [pid]
    data = patterns.input_for(conn, pid)
    data.name = "Kalle"
    patterns.update(conn, config, pid, data, None)
    assert find(conn, "ella") == [] and find(conn, "kalle") == [pid]
    # Renaming a tag outside the pattern needs a re-index of the affected patterns.
    tag = conn.execute("SELECT id FROM tags WHERE slug = 'dress'").fetchone()[0]
    patterns.bulk_apply(conn, [pid], "add_tags", [tag])
    conn.execute("UPDATE tags SET name = 'Šatičky' WHERE id = ?", (tag,))
    assert find(conn, "saticky") == []
    search.reindex_patterns(conn, [pid])
    assert find(conn, "saticky") == [pid]


def test_reindex_all(conn, config):
    ids = [create_pattern(conn, config, name) for name in ("Ella", "Kalle", "Ronja")]
    conn.execute("INSERT INTO patterns_fts (patterns_fts) VALUES ('delete-all')")
    assert find(conn, "ella") == []
    assert search.reindex_all(conn) == 3
    assert find(conn, "kalle") == [ids[1]]
