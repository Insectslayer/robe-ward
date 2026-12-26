-- The cover is one of the pattern's own files, marked with is_cover (SPEC §5.6), instead of a
-- separate generated file of kind 'cover'. Covers generated so far are kept: each becomes a normal
-- file "náhled.webp" of kind 'other' that is the cover. SQLite can't change a CHECK constraint, so
-- the table is rebuilt (nothing references it).
CREATE TABLE pattern_files_new (
    id                 INTEGER PRIMARY KEY,
    pattern_id         INTEGER NOT NULL REFERENCES patterns (id) ON DELETE CASCADE,
    kind               TEXT NOT NULL CHECK (kind IN ('instructions', 'pattern', 'other')),
    is_cover           INTEGER NOT NULL DEFAULT 0 CHECK (is_cover IN (0, 1)),
    label              TEXT,
    original_filename  TEXT,
    stored_path        TEXT NOT NULL,
    sha256             TEXT,
    size_bytes         INTEGER,
    page_count         INTEGER,
    page_width_mm      REAL,
    page_height_mm     REAL,
    added_at           TEXT NOT NULL
);

INSERT INTO pattern_files_new
    (id, pattern_id, kind, is_cover, label, original_filename, stored_path, sha256, size_bytes,
     page_count, page_width_mm, page_height_mm, added_at)
SELECT id, pattern_id, iif(kind = 'cover', 'other', kind), kind = 'cover', label,
       iif(kind = 'cover', 'náhled.webp', original_filename), stored_path, sha256, size_bytes,
       page_count, page_width_mm, page_height_mm, added_at
FROM pattern_files;

DROP TABLE pattern_files;
ALTER TABLE pattern_files_new RENAME TO pattern_files;

CREATE INDEX pattern_files_pattern ON pattern_files (pattern_id);
CREATE INDEX pattern_files_sha256 ON pattern_files (sha256);
CREATE UNIQUE INDEX pattern_files_one_cover ON pattern_files (pattern_id) WHERE is_cover = 1;
