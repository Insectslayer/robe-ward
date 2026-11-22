"""Sizes and size systems (SPEC §5.3).

A size system is the ``kind`` of its sizes; there is no table of systems. Grouped results have
the shape ``[{"kind": "EU", "sizes": [size, ...]}, ...]`` with systems in Czech alphabetical
order and sizes by ``sort_order``. Size dicts carry the size columns plus ``color`` (the color
slug) and, for a pattern's sizes, ``position`` (1-based rank within the whole system).
"""

import sqlite3
from collections.abc import Iterable
from typing import Any

from robeward import czech, db
from robeward.models import ValidationError

EN_DASH = "–"
#: Systems whose labels are self-explanatory, shown without the system name in summaries.
UNPREFIXED_SYSTEMS = frozenset({"Mezinárodní"})
MAX_LABEL_LENGTH = 30
MAX_KIND_LENGTH = 50

_COLUMNS = "s.id, s.kind, s.label, s.sort_order, s.is_hidden, s.color_id, c.slug AS color"
_RANKED = """
    (SELECT sizes.*, ROW_NUMBER() OVER (PARTITION BY kind ORDER BY sort_order, id) AS position
     FROM sizes)
"""
_ORDER = "ORDER BY s.kind COLLATE LOCALE, s.sort_order, s.id"


def _group(rows: Iterable[Any]) -> list[dict]:
    groups: list[dict] = []
    for row in rows:
        size = dict(row)
        if not groups or groups[-1]["kind"] != size["kind"]:
            groups.append({"kind": size["kind"], "sizes": []})
        groups[-1]["sizes"].append(size)
    return groups


def systems(conn: sqlite3.Connection, include_hidden: bool = False) -> list[dict]:
    """All size systems with their sizes."""
    hidden = "" if include_hidden else "WHERE s.is_hidden = 0"
    rows = conn.execute(
        f"SELECT {_COLUMNS}, s.position FROM {_RANKED} s "
        f"LEFT JOIN colors c ON c.id = s.color_id {hidden} {_ORDER}"
    )
    return _group(rows)


def get_sizes(conn: sqlite3.Connection, size_ids: Iterable[int]) -> list[dict]:
    """Existing sizes among ``size_ids`` (unknown ids are left out)."""
    ids = list(dict.fromkeys(int(i) for i in size_ids))
    if not ids:
        return []
    marks = ",".join("?" * len(ids))
    rows = conn.execute(f"SELECT {_COLUMNS} FROM sizes s LEFT JOIN colors c ON c.id = s.color_id "
                        f"WHERE s.id IN ({marks}) {_ORDER}", ids)
    return [dict(r) for r in rows]


def system_exists(conn: sqlite3.Connection, kind: str) -> bool:
    """True if a system with this name exists (case- and diacritic-insensitive)."""
    row = conn.execute("SELECT 1 FROM sizes WHERE fold(kind) = ? LIMIT 1",
                       (czech.fold(kind),)).fetchone()
    return row is not None


def parse_labels(text: str) -> list[str]:
    """Labels from a comma-separated list, trimmed, empty ones and duplicates dropped."""
    labels = (" ".join(part.split()) for part in (text or "").split(","))
    return list(dict.fromkeys(label for label in labels if label))


def create_system(conn: sqlite3.Connection, kind: str, labels: Iterable[str]) -> list[int]:
    """Create a new size system with ``labels`` in the given order; returns the new size ids.

    Raises ``ValidationError`` (fields ``kind``/``labels``) for an empty or existing name or no
    labels.
    """
    kind = " ".join((kind or "").split())
    clean = list(dict.fromkeys(" ".join(label.split()) for label in labels if label.strip()))
    errors = {}
    if not kind:
        errors["kind"] = "Vyplňte název systému velikostí."
    elif len(kind) > MAX_KIND_LENGTH:
        errors["kind"] = f"Název může mít nejvýše {MAX_KIND_LENGTH} znaků."
    elif system_exists(conn, kind):
        errors["kind"] = f"Systém velikostí „{kind}“ už existuje."
    if not clean:
        errors["labels"] = "Zadejte alespoň jednu velikost."
    elif any(len(label) > MAX_LABEL_LENGTH for label in clean):
        errors["labels"] = f"Velikost může mít nejvýše {MAX_LABEL_LENGTH} znaků."
    if errors:
        raise ValidationError(errors)
    with db.transaction(conn):
        return [
            int(conn.execute("INSERT INTO sizes (kind, label, sort_order) VALUES (?, ?, ?)",
                             (kind, label, order)).lastrowid)
            for order, label in enumerate(clean, start=1)
        ]


def sizes_for_pattern(conn: sqlite3.Connection, pattern_id: int) -> list[dict]:
    """The pattern's sizes grouped by system (hidden sizes included), with ``position``."""
    return sizes_for_patterns(conn, [pattern_id])[pattern_id]


def sizes_for_patterns(conn: sqlite3.Connection,
                       pattern_ids: Iterable[int]) -> dict[int, list[dict]]:
    """``sizes_for_pattern`` for many patterns at once (e.g. library cards)."""
    ids = list(dict.fromkeys(int(i) for i in pattern_ids))
    if not ids:
        return {}
    marks = ",".join("?" * len(ids))
    rows = conn.execute(
        f"""
        SELECT ps.pattern_id, {_COLUMNS}, s.position
        FROM pattern_sizes ps JOIN {_RANKED} s ON s.id = ps.size_id
        LEFT JOIN colors c ON c.id = s.color_id
        WHERE ps.pattern_id IN ({marks}) {_ORDER}
        """,
        ids,
    ).fetchall()
    by_pattern: dict[int, list] = {pid: [] for pid in ids}
    for row in rows:
        size = dict(row)
        by_pattern[size.pop("pattern_id")].append(size)
    return {pid: _group(rows) for pid, rows in by_pattern.items()}


def _runs(sizes: list[dict]) -> list[str]:
    """Labels as contiguous runs by position: ["34", "38–42"]."""
    runs: list[list[dict]] = []
    for index, size in enumerate(sizes):
        position = size.get("position", index + 1)
        if runs and position == runs[-1][-1].get("position", index) + 1:
            runs[-1].append(size)
        else:
            runs.append([size])
    return [run[0]["label"] if len(run) == 1 else f"{run[0]['label']}{EN_DASH}{run[-1]['label']}"
            for run in runs]


def summary(sizes_grouped: list[dict]) -> str:
    """Short summary like "EU 34–52, XS–L" or "EU 34, 38–42".

    Contiguous sizes (by position within the system) become ranges. Each system is prefixed with
    its name, except self-explanatory ones (``UNPREFIXED_SYSTEMS``).
    """
    parts = []
    for group in sizes_grouped:
        if not group["sizes"]:
            continue
        runs = ", ".join(_runs(group["sizes"]))
        parts.append(runs if group["kind"] in UNPREFIXED_SYSTEMS else f"{group['kind']} {runs}")
    return ", ".join(parts)
