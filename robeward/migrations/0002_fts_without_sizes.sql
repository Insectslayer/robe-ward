-- Sizes are found with the size filter only: rebuild the search index without size_labels.
-- FTS5 tables can't drop a column. The rows match what search.index_pattern writes.
DROP TABLE patterns_fts;

CREATE VIRTUAL TABLE patterns_fts USING fts5 (
    name, fabric_notes, hardware, notes, tag_names,
    content = '',
    contentless_delete = 1,
    tokenize = 'unicode61 remove_diacritics 2'
);

INSERT INTO patterns_fts (rowid, name, fabric_notes, hardware, notes, tag_names)
SELECT p.id, p.name, coalesce(p.fabric_notes, ''), coalesce(p.hardware, ''), coalesce(p.notes, ''),
       coalesce((SELECT group_concat(t.name, ' ' ORDER BY t.kind, t.sort_order, t.name COLLATE LOCALE)
                 FROM pattern_tags pt JOIN tags t ON t.id = pt.tag_id
                 WHERE pt.pattern_id = p.id), '')
FROM patterns p;
