"""Built-in vocabulary rows, inserted idempotently by slug at startup.

Existing rows are never modified (the user may have renamed, hidden or reordered them);
only missing slugs are added. Later versions can add entries here safely.
"""

from __future__ import annotations

import sqlite3

from robeward import vocab
from robeward.db import transaction


def _even(start: int, stop: int, step: int = 2) -> list[str]:
    return [str(n) for n in range(start, stop + 1, step)]


SIZE_SYSTEM_SIZES: dict[str, list[str]] = {
    "eu_women": _even(30, 64),
    "eu_men": _even(42, 66),
    "letter": ["XXS", "XS", "S", "M", "L", "XL", "XXL", "3XL", "4XL", "5XL"],
    "kids_height": _even(50, 176, 6),
    "us_women": ["00", *_even(0, 30)],
    "uk_women": _even(4, 32),
}

# Measurement types offered in the "fits my measurements" filter.
FILTERABLE_MEASUREMENTS = {"height", "bust", "high_bust", "underbust", "waist", "high_hip",
                           "hip", "neck", "inseam", "thigh"}


def apply(conn: sqlite3.Connection) -> None:
    with transaction(conn):
        for kind, entries in vocab.TAG_KINDS.items():
            for order, slug in enumerate(entries):
                conn.execute(
                    "INSERT OR IGNORE INTO tags (kind, slug, sort_order) VALUES (?, ?, ?)",
                    (kind, slug, order),
                )

        for order, slug in enumerate(vocab.SIZE_SYSTEMS):
            conn.execute(
                "INSERT OR IGNORE INTO size_systems (slug, sort_order) VALUES (?, ?)",
                (slug, order),
            )
            system_id = conn.execute("SELECT id FROM size_systems WHERE slug = ?",
                                     (slug,)).fetchone()[0]
            has_sizes = conn.execute("SELECT 1 FROM sizes WHERE system_id = ? LIMIT 1",
                                     (system_id,)).fetchone()
            if not has_sizes:  # don't re-add sizes the user deleted
                conn.executemany(
                    "INSERT INTO sizes (system_id, label, ordinal) VALUES (?, ?, ?)",
                    [(system_id, label, i) for i, label in
                     enumerate(SIZE_SYSTEM_SIZES[slug])],
                )

        for order, slug in enumerate(vocab.MEASUREMENT_TYPES):
            conn.execute(
                "INSERT OR IGNORE INTO measurement_types (slug, sort_order, is_filterable) "
                "VALUES (?, ?, ?)",
                (slug, order, int(slug in FILTERABLE_MEASUREMENTS)),
            )
