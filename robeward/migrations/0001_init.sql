-- Robe Ward initial schema. Lengths are SI with the unit in the column name.
-- Vocabulary rule: built-in rows have a slug and name = NULL (display name comes from
-- the gettext catalog); user rows have slug = NULL and a literal name; renaming a
-- built-in sets name, which overrides the translation.

CREATE TABLE tags (
    id          INTEGER PRIMARY KEY,
    kind        TEXT NOT NULL CHECK (kind IN ('garment_type', 'audience', 'general')),
    slug        TEXT,
    name        TEXT,
    is_hidden   INTEGER NOT NULL DEFAULT 0,
    sort_order  INTEGER NOT NULL DEFAULT 0,
    CHECK (slug IS NOT NULL OR name IS NOT NULL),
    UNIQUE (kind, slug),
    UNIQUE (kind, name COLLATE NOCASE)
);

CREATE TABLE size_systems (
    id          INTEGER PRIMARY KEY,
    slug        TEXT UNIQUE,
    name        TEXT UNIQUE COLLATE NOCASE,
    is_hidden   INTEGER NOT NULL DEFAULT 0,
    sort_order  INTEGER NOT NULL DEFAULT 0,
    CHECK (slug IS NOT NULL OR name IS NOT NULL)
);

CREATE TABLE sizes (
    id          INTEGER PRIMARY KEY,
    system_id   INTEGER NOT NULL REFERENCES size_systems(id) ON DELETE CASCADE,
    label       TEXT NOT NULL,
    ordinal     INTEGER NOT NULL,
    UNIQUE (system_id, label)
);
CREATE INDEX sizes_system_ordinal ON sizes(system_id, ordinal);

CREATE TABLE measurement_types (
    id            INTEGER PRIMARY KEY,
    slug          TEXT UNIQUE,
    name          TEXT UNIQUE COLLATE NOCASE,
    is_hidden     INTEGER NOT NULL DEFAULT 0,
    sort_order    INTEGER NOT NULL DEFAULT 0,
    is_filterable INTEGER NOT NULL DEFAULT 1,
    CHECK (slug IS NOT NULL OR name IS NOT NULL)
);

CREATE TABLE patterns (
    id                   INTEGER PRIMARY KEY,
    name                 TEXT NOT NULL,
    designer             TEXT,
    difficulty           INTEGER CHECK (difficulty BETWEEN 1 AND 5),
    fabrics              TEXT,
    fabric_requirement   TEXT,
    fabric_width_cm      REAL CHECK (fabric_width_cm > 0),
    fabric_length_max_m  REAL CHECK (fabric_length_max_m > 0),
    notions              TEXT,
    source_url           TEXT,
    purchase_date        TEXT,
    price                NUMERIC CHECK (price >= 0),
    currency             TEXT,
    license              TEXT,
    is_made              INTEGER NOT NULL DEFAULT 0,
    rating               INTEGER CHECK (rating BETWEEN 1 AND 5),
    is_favorite          INTEGER NOT NULL DEFAULT 0,
    notes                TEXT,
    cover_source         TEXT NOT NULL DEFAULT 'auto' CHECK (cover_source IN ('auto', 'upload')),
    cover_file_id        INTEGER REFERENCES pattern_files(id) ON DELETE SET NULL,
    created_at           TEXT NOT NULL,
    updated_at           TEXT NOT NULL,
    deleted_at           TEXT
);
CREATE INDEX patterns_deleted ON patterns(deleted_at);

CREATE TABLE pattern_files (
    id                 INTEGER PRIMARY KEY,
    pattern_id         INTEGER NOT NULL REFERENCES patterns(id) ON DELETE CASCADE,
    role               TEXT NOT NULL DEFAULT 'other'
                       CHECK (role IN ('instructions', 'print', 'copyshop', 'projector', 'other')),
    label              TEXT,
    original_filename  TEXT NOT NULL,
    stored_path        TEXT NOT NULL UNIQUE,
    sha256             TEXT NOT NULL,
    size_bytes         INTEGER NOT NULL,
    page_count         INTEGER NOT NULL,
    page_width_mm      REAL,
    page_height_mm     REAL,
    sort_order         INTEGER NOT NULL DEFAULT 0,
    added_at           TEXT NOT NULL
);
CREATE INDEX pattern_files_pattern ON pattern_files(pattern_id, sort_order);
CREATE INDEX pattern_files_sha256 ON pattern_files(sha256);

CREATE TABLE pattern_tags (
    pattern_id  INTEGER NOT NULL REFERENCES patterns(id) ON DELETE CASCADE,
    tag_id      INTEGER NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
    PRIMARY KEY (pattern_id, tag_id)
);
CREATE INDEX pattern_tags_tag ON pattern_tags(tag_id);

CREATE TABLE pattern_sizes (
    pattern_id  INTEGER NOT NULL REFERENCES patterns(id) ON DELETE CASCADE,
    size_id     INTEGER NOT NULL REFERENCES sizes(id) ON DELETE CASCADE,
    PRIMARY KEY (pattern_id, size_id)
);
CREATE INDEX pattern_sizes_size ON pattern_sizes(size_id);

CREATE TABLE pattern_measurements (
    pattern_id           INTEGER NOT NULL REFERENCES patterns(id) ON DELETE CASCADE,
    size_id              INTEGER NOT NULL REFERENCES sizes(id) ON DELETE CASCADE,
    measurement_type_id  INTEGER NOT NULL REFERENCES measurement_types(id) ON DELETE CASCADE,
    value_cm             REAL NOT NULL CHECK (value_cm > 0),
    PRIMARY KEY (pattern_id, size_id, measurement_type_id)
);
CREATE INDEX pattern_measurements_type ON pattern_measurements(measurement_type_id, value_cm);

-- Full-text index; rowid = patterns.id. Maintained by robeward.search (app code),
-- because tag_names holds localized display names that SQL triggers can't compute.
CREATE VIRTUAL TABLE patterns_fts USING fts5(
    name, designer, fabrics, notions, notes, tag_names,
    tokenize = 'unicode61 remove_diacritics 2'
);
