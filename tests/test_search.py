import pytest

from robeward import db, search
from robeward.models import patterns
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
    assert find(conn, "saty") == [pid]  # diacritics removed
    assert find(conn, "visk") == [pid]  # prefix
    assert find(conn, "prodl") == [pid]
    assert find(conn, "leto") == [pid]
    assert find(conn, "ella zip") == [pid]
    # Sizes aren't searchable, only filterable.
    assert find(conn, "40") == find(conn, "EU") == find(conn, "Mezinárodní") == []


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


def test_migration_drops_sizes_from_the_index(conn, config):
    """0002 rebuilds an index that has size_labels, with the same rows the app writes."""
    ella = create_pattern(conn, config, "Šaty Ella", notes="prodloužit",
                          tags={"garment_type": ["Šaty"], "general": ["léto"]},
                          sizes={"EU": ["40"]})
    kalle = create_pattern(conn, config, "Kalle")
    conn.execute("DROP TABLE patterns_fts")
    conn.execute("CREATE VIRTUAL TABLE patterns_fts USING fts5 (name, fabric_notes, hardware, "
                 "notes, tag_names, size_labels, content = '', contentless_delete = 1, "
                 "tokenize = 'unicode61 remove_diacritics 2')")
    conn.execute("INSERT INTO patterns_fts (rowid, name, size_labels) VALUES (?, 'Ella', 'EU 40')",
                 (ella,))
    assert find(conn, "40") == [ella]
    conn.execute("PRAGMA user_version = 1")
    db.migrate(conn)
    assert find(conn, "40") == []
    assert find(conn, "saty leto prodlouzit") == [ella]
    assert find(conn, "kalle") == [kalle]
    patterns.set_notes(conn, ella, None, None)  # rows can still be replaced
    assert find(conn, "prodlouzit") == [] and find(conn, "leto") == [ella]
