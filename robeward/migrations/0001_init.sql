-- Initial schema (docs/SPEC.md §5, docs/schema.drawio) and built-in seeds.

CREATE TABLE colors (
    id          INTEGER PRIMARY KEY,
    slug        TEXT NOT NULL UNIQUE,
    name        TEXT NOT NULL,
    sort_order  INTEGER NOT NULL
);

CREATE TABLE tags (
    id          INTEGER PRIMARY KEY,
    kind        TEXT NOT NULL CHECK (kind IN ('garment_type', 'audience', 'fabric', 'general')),
    slug        TEXT,
    name        TEXT NOT NULL,
    is_hidden   INTEGER NOT NULL DEFAULT 0 CHECK (is_hidden IN (0, 1)),
    sort_order  INTEGER NOT NULL DEFAULT 0,
    color_id    INTEGER REFERENCES colors (id),
    UNIQUE (kind, slug),
    UNIQUE (kind, name COLLATE NOCASE)
);

CREATE TABLE sizes (
    id          INTEGER PRIMARY KEY,
    kind        TEXT NOT NULL,
    label       TEXT NOT NULL,
    sort_order  INTEGER NOT NULL,
    is_hidden   INTEGER NOT NULL DEFAULT 0 CHECK (is_hidden IN (0, 1)),
    color_id    INTEGER REFERENCES colors (id),
    UNIQUE (kind, label)
);

CREATE TABLE patterns (
    id            INTEGER PRIMARY KEY,
    name          TEXT NOT NULL,
    fabric_notes  TEXT,
    hardware      TEXT,
    is_made       INTEGER NOT NULL DEFAULT 0 CHECK (is_made IN (0, 1)),
    is_favorite   INTEGER NOT NULL DEFAULT 0 CHECK (is_favorite IN (0, 1)),
    notes         TEXT,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    deleted_at    TEXT
);

CREATE TABLE pattern_tags (
    pattern_id  INTEGER NOT NULL REFERENCES patterns (id) ON DELETE CASCADE,
    tag_id      INTEGER NOT NULL REFERENCES tags (id) ON DELETE CASCADE,
    PRIMARY KEY (pattern_id, tag_id)
) WITHOUT ROWID;
CREATE INDEX pattern_tags_tag ON pattern_tags (tag_id);

CREATE TABLE pattern_sizes (
    pattern_id  INTEGER NOT NULL REFERENCES patterns (id) ON DELETE CASCADE,
    size_id     INTEGER NOT NULL REFERENCES sizes (id) ON DELETE CASCADE,
    PRIMARY KEY (pattern_id, size_id)
) WITHOUT ROWID;
CREATE INDEX pattern_sizes_size ON pattern_sizes (size_id);

CREATE TABLE pattern_files (
    id                 INTEGER PRIMARY KEY,
    pattern_id         INTEGER NOT NULL REFERENCES patterns (id) ON DELETE CASCADE,
    kind               TEXT NOT NULL CHECK (kind IN ('cover', 'instructions', 'pattern', 'other')),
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
CREATE INDEX pattern_files_pattern ON pattern_files (pattern_id);
CREATE INDEX pattern_files_sha256 ON pattern_files (sha256);
CREATE UNIQUE INDEX pattern_files_one_cover ON pattern_files (pattern_id) WHERE kind = 'cover';

-- Search index, keyed by pattern id (rowid). Contentless: app code inserts and deletes rows.
CREATE VIRTUAL TABLE patterns_fts USING fts5 (
    name, fabric_notes, hardware, notes, tag_names, size_labels,
    content = '',
    contentless_delete = 1,
    tokenize = 'unicode61 remove_diacritics 2'
);

-- ---------------------------------------------------------------------------------------------
-- Seeds
-- ---------------------------------------------------------------------------------------------

INSERT INTO colors (slug, name, sort_order) VALUES
    ('gray', 'Šedá', 1),
    ('red', 'Červená', 2),
    ('orange', 'Oranžová', 3),
    ('yellow', 'Žlutá', 4),
    ('green', 'Zelená', 5),
    ('teal', 'Tyrkysová', 6),
    ('blue', 'Modrá', 7),
    ('purple', 'Fialová', 8),
    ('pink', 'Růžová', 9),
    ('brown', 'Hnědá', 10);

INSERT INTO tags (kind, slug, name, sort_order) VALUES
    ('garment_type', 'dress', 'Šaty', 1),
    ('garment_type', 'skirt', 'Sukně', 2),
    ('garment_type', 'trousers', 'Kalhoty', 3),
    ('garment_type', 'shorts', 'Šortky', 4),
    ('garment_type', 'jumpsuit', 'Overal', 5),
    ('garment_type', 'top', 'Top', 6),
    ('garment_type', 'shirt', 'Košile', 7),
    ('garment_type', 't_shirt', 'Tričko', 8),
    ('garment_type', 'blouse', 'Halenka', 9),
    ('garment_type', 'jacket', 'Bunda', 10),
    ('garment_type', 'coat', 'Kabát', 11),
    ('garment_type', 'vest', 'Vesta', 12),
    ('garment_type', 'cardigan', 'Kardigan', 13),
    ('garment_type', 'sweater', 'Svetr', 14),
    ('garment_type', 'hoodie', 'Mikina', 15),
    ('garment_type', 'underwear', 'Spodní prádlo', 16),
    ('garment_type', 'swimwear', 'Plavky', 17),
    ('garment_type', 'sleepwear', 'Na spaní', 18),
    ('garment_type', 'activewear', 'Sportovní', 19),
    ('garment_type', 'accessory', 'Doplňky', 20),
    ('garment_type', 'bag', 'Taška', 21),
    ('garment_type', 'hat', 'Pokrývka hlavy', 22),
    ('audience', 'women', 'Ženy', 1),
    ('audience', 'men', 'Muži', 2),
    ('audience', 'unisex', 'Unisex', 3),
    ('audience', 'kids', 'Děti', 4),
    ('audience', 'teens', 'Dospívající', 5),
    ('audience', 'baby', 'Miminka', 6),
    ('audience', 'plus_size', 'Nadměrné velikosti', 7),
    ('audience', 'maternity', 'Těhotenské', 8),
    ('fabric', 'cotton', 'Bavlna', 1),
    ('fabric', 'linen', 'Len', 2),
    ('fabric', 'viscose', 'Viskóza', 3),
    ('fabric', 'silk', 'Hedvábí', 4),
    ('fabric', 'wool', 'Vlna', 5),
    ('fabric', 'jersey', 'Úplet', 6),
    ('fabric', 'sweatshirt', 'Teplákovina', 7),
    ('fabric', 'fleece', 'Fleece', 8),
    ('fabric', 'softshell', 'Softshell', 9),
    ('fabric', 'denim', 'Džínovina', 10),
    ('fabric', 'flannel', 'Flanel', 11),
    ('fabric', 'chiffon', 'Šifon', 12),
    ('fabric', 'satin', 'Satén', 13),
    ('fabric', 'lining', 'Podšívka', 14);

-- EU 30–66, step 2
WITH RECURSIVE n(v) AS (SELECT 30 UNION ALL SELECT v + 2 FROM n WHERE v < 66)
INSERT INTO sizes (kind, label, sort_order) SELECT 'EU', CAST(v AS TEXT), v FROM n;

-- US 00, 0–30, step 2
INSERT INTO sizes (kind, label, sort_order) VALUES ('US', '00', -1);
WITH RECURSIVE n(v) AS (SELECT 0 UNION ALL SELECT v + 2 FROM n WHERE v < 30)
INSERT INTO sizes (kind, label, sort_order) SELECT 'US', CAST(v AS TEXT), v FROM n;

-- UK 4–32, step 2
WITH RECURSIVE n(v) AS (SELECT 4 UNION ALL SELECT v + 2 FROM n WHERE v < 32)
INSERT INTO sizes (kind, label, sort_order) SELECT 'UK', CAST(v AS TEXT), v FROM n;

INSERT INTO sizes (kind, label, sort_order) VALUES
    ('Mezinárodní', 'XXS', 1),
    ('Mezinárodní', 'XS', 2),
    ('Mezinárodní', 'S', 3),
    ('Mezinárodní', 'M', 4),
    ('Mezinárodní', 'L', 5),
    ('Mezinárodní', 'XL', 6),
    ('Mezinárodní', 'XXL', 7),
    ('Mezinárodní', '3XL', 8),
    ('Mezinárodní', '4XL', 9),
    ('Mezinárodní', '5XL', 10);

-- Dětské 50–176, step 6 (body height in cm)
WITH RECURSIVE n(v) AS (SELECT 50 UNION ALL SELECT v + 6 FROM n WHERE v < 176)
INSERT INTO sizes (kind, label, sort_order) SELECT 'Dětské', CAST(v AS TEXT), v FROM n;
