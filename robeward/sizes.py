"""Size systems and sizes, a pattern's sizes, size summaries and the size chart
(pattern_measurements), and the "fits my measurements" query of the library filters.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterable, Mapping

from robeward import vocab
from robeward.db import sort_key
from robeward.i18n import _
from robeward.models.common import ValidationError, match_key, placeholders

MAX_SYSTEM_NAME_LEN = 60
MAX_SIZE_LABEL_LEN = 20
MAX_SIZES_PER_SYSTEM = 100
DEFAULT_CHART_COLUMNS = ("bust", "waist", "hip")
RANGE_DASH = "–"
DEFAULT_TOLERANCE_CM = 2.0
# Absorbs float rounding at the tolerance edges (values are entered with ≤ 1 decimal).
FIT_EPSILON_CM = 1e-6


# --- size systems ------------------------------------------------------------------------

def system_display_name(row) -> str:
    return vocab.display_name("size_system", row["slug"], row["name"])


def list_systems(conn: sqlite3.Connection, include_hidden: bool = False) -> list[dict]:
    """Size systems in display order, each with its sizes:
    [{id, slug, name, display_name, is_hidden, sizes: [{id, label, ordinal}]}]."""
    sql = "SELECT * FROM size_systems" + ("" if include_hidden else " WHERE is_hidden = 0")
    systems = [{"id": r["id"], "slug": r["slug"], "name": r["name"],
                "display_name": system_display_name(r), "is_hidden": bool(r["is_hidden"]),
                "sort_order": r["sort_order"], "sizes": []}
               for r in conn.execute(sql)]
    systems.sort(key=lambda s: (s["sort_order"], sort_key(s["display_name"])))
    by_id = {s["id"]: s for s in systems}
    for r in conn.execute("SELECT id, system_id, label, ordinal FROM sizes "
                          "ORDER BY system_id, ordinal, id"):
        if r["system_id"] in by_id:
            by_id[r["system_id"]]["sizes"].append(
                {"id": r["id"], "label": r["label"], "ordinal": r["ordinal"]})
    return systems


def get_system(conn: sqlite3.Connection, system_id: int) -> dict | None:
    for s in list_systems(conn, include_hidden=True):
        if s["id"] == system_id:
            return s
    return None


def parse_size_labels(text: str) -> list[str]:
    """Split user input like "0, 2, 4" or one label per line into labels (order kept,
    duplicates dropped)."""
    labels: list[str] = []
    for part in re.split(r"[,;\n]+", text or ""):
        label = " ".join(part.split())
        if label and label not in labels:
            labels.append(label)
    return labels


def create_size_system(conn: sqlite3.Connection, name: str, labels: Iterable[str]) -> int:
    """Create a user size system with ordered sizes (call inside a transaction).
    Raises ValidationError (field "name" or "sizes")."""
    name = " ".join((name or "").split())
    labels = [label.strip() for label in labels if label and label.strip()]
    if not name:
        raise ValidationError(_("Enter a name for the size system."), field="name")
    if len(name) > MAX_SYSTEM_NAME_LEN:
        raise ValidationError(_("The name is too long."), field="name")
    key = match_key(name)
    for s in list_systems(conn, include_hidden=True):
        if match_key(s["display_name"]) == key or (s["slug"] and not s["name"] and key in {
                match_key(n) for n in vocab.all_locale_names("size_system", s["slug"])}):
            raise ValidationError(_("A size system with this name already exists."),
                                  field="name")
    if not labels:
        raise ValidationError(_("Enter at least one size."), field="sizes")
    if len(labels) > MAX_SIZES_PER_SYSTEM:
        raise ValidationError(_("Too many sizes."), field="sizes")
    if any(len(label) > MAX_SIZE_LABEL_LEN for label in labels):
        raise ValidationError(_("A size label is too long."), field="sizes")
    if len({match_key(label) for label in labels}) != len(labels):
        raise ValidationError(_("Each size can only be listed once."), field="sizes")
    order = conn.execute("SELECT coalesce(max(sort_order), -1) + 1 FROM size_systems"
                         ).fetchone()[0]
    system_id = conn.execute("INSERT INTO size_systems (name, sort_order) VALUES (?, ?)",
                             (name, order)).lastrowid
    conn.executemany("INSERT INTO sizes (system_id, label, ordinal) VALUES (?, ?, ?)",
                     [(system_id, label, i) for i, label in enumerate(labels)])
    return system_id


def expand_range(sizes: list[dict], from_id: int, to_id: int) -> list[int]:
    """Ids of all sizes between two sizes of one system (inclusive, either direction).
    `sizes` is the system's size list in ordinal order."""
    ids = [s["id"] for s in sizes]
    if from_id not in ids or to_id not in ids:
        raise ValueError("size not in system")
    a, b = sorted((ids.index(from_id), ids.index(to_id)))
    return ids[a:b + 1]


# --- a pattern's sizes ---------------------------------------------------------------------

def pattern_size_ids(conn: sqlite3.Connection, pattern_id: int) -> list[int]:
    return [r[0] for r in conn.execute(
        "SELECT ps.size_id FROM pattern_sizes ps JOIN sizes s ON s.id = ps.size_id "
        "WHERE ps.pattern_id = ? ORDER BY s.system_id, s.ordinal", (pattern_id,))]


def set_pattern_sizes(conn: sqlite3.Connection, pattern_id: int,
                      size_ids: Iterable[int]) -> None:
    """Replace the pattern's sizes; chart rows of removed sizes are deleted. Unknown size
    ids are ignored. Call inside a transaction."""
    wanted = set(size_ids)
    if wanted:
        wanted = {r[0] for r in conn.execute(
            f"SELECT id FROM sizes WHERE id IN ({placeholders(wanted)})", list(wanted))}
    current = set(pattern_size_ids(conn, pattern_id))
    removed = current - wanted
    if removed:
        args = [pattern_id, *removed]
        conn.execute(f"DELETE FROM pattern_sizes WHERE pattern_id = ? AND size_id IN "
                     f"({placeholders(removed)})", args)
        conn.execute(f"DELETE FROM pattern_measurements WHERE pattern_id = ? AND size_id IN "
                     f"({placeholders(removed)})", args)
    conn.executemany("INSERT INTO pattern_sizes (pattern_id, size_id) VALUES (?, ?)",
                     [(pattern_id, s) for s in wanted - current])


def sizes_by_system(conn: sqlite3.Connection, pattern_ids: Iterable[int]
                    ) -> dict[int, list[dict]]:
    """{pattern_id: [{system (dict as in list_systems, all sizes), selected: [size, …]}]}
    in system display order."""
    ids = list(pattern_ids)
    out: dict[int, list[dict]] = {pid: [] for pid in ids}
    if not ids:
        return out
    systems = {s["id"]: s for s in list_systems(conn, include_hidden=True)}
    order = {sid: i for i, sid in enumerate(systems)}
    rows = conn.execute(
        f"SELECT ps.pattern_id, s.id, s.system_id FROM pattern_sizes ps "
        f"JOIN sizes s ON s.id = ps.size_id WHERE ps.pattern_id IN ({placeholders(ids)})",
        ids).fetchall()
    chosen: dict[int, dict[int, set[int]]] = {}
    for pid, size_id, system_id in rows:
        chosen.setdefault(pid, {}).setdefault(system_id, set()).add(size_id)
    for pid, by_system in chosen.items():
        for system_id in sorted(by_system, key=lambda sid: order.get(sid, 0)):
            system = systems[system_id]
            out[pid].append({"system": system,
                             "selected": [s for s in system["sizes"]
                                          if s["id"] in by_system[system_id]]})
    return out


def format_selection(all_sizes: list[dict], selected_ids: set[int]) -> str:
    """Compact label list: consecutive runs (by position in the system) of 3+ sizes as
    "34–40", others listed: "34–40, 44, 46"."""
    runs: list[list[str]] = []
    current: list[str] = []
    for size in all_sizes:
        if size["id"] in selected_ids:
            current.append(size["label"])
        elif current:
            runs.append(current)
            current = []
    if current:
        runs.append(current)
    parts: list[str] = []
    for run in runs:
        if len(run) >= 3:
            parts.append(f"{run[0]}{RANGE_DASH}{run[-1]}")
        else:
            parts.extend(run)
    return ", ".join(parts)


def summary_parts(groups: list[dict]) -> list[str]:
    """["EU women 34–52", "Letter sizes XS–XL"] for the groups of `sizes_by_system`."""
    out = []
    for g in groups:
        sizes = format_selection(g["system"]["sizes"], {s["id"] for s in g["selected"]})
        # Translators: size summary, e.g. "EU women 34–52".
        out.append(_("%(system)s %(sizes)s") % {"system": g["system"]["display_name"],
                                                "sizes": sizes})
    return out


def size_summaries(conn: sqlite3.Connection, pattern_ids: Iterable[int]) -> dict[int, str]:
    """{pattern_id: "EU women 34–52 · Letter sizes XS–XL"} (empty string if no sizes)."""
    return {pid: " · ".join(summary_parts(groups))
            for pid, groups in sizes_by_system(conn, pattern_ids).items()}


# --- measurement types & size chart ------------------------------------------------------

def measurement_display_name(row) -> str:
    return vocab.display_name("measurement_type", row["slug"], row["name"])


def list_measurement_types(conn: sqlite3.Connection, include_hidden: bool = False) -> list[dict]:
    sql = "SELECT * FROM measurement_types" + ("" if include_hidden else " WHERE is_hidden = 0")
    out = [{"id": r["id"], "slug": r["slug"], "name": r["name"],
            "display_name": measurement_display_name(r), "is_hidden": bool(r["is_hidden"]),
            "is_filterable": bool(r["is_filterable"]), "sort_order": r["sort_order"]}
           for r in conn.execute(sql)]
    out.sort(key=lambda m: (m["sort_order"], sort_key(m["display_name"])))
    return out


def default_chart_columns(conn: sqlite3.Connection, system_slugs: Iterable[str | None]
                          ) -> list[int]:
    """Measurement type ids suggested for a new chart: bust, waist, hip, plus height
    first when a kids_height system is used."""
    slugs = list(DEFAULT_CHART_COLUMNS)
    if "kids_height" in set(system_slugs):
        slugs.insert(0, "height")
    rows = {r["slug"]: r["id"] for r in conn.execute(
        "SELECT id, slug FROM measurement_types WHERE slug IS NOT NULL AND is_hidden = 0")}
    return [rows[s] for s in slugs if s in rows]


def get_chart(conn: sqlite3.Connection, pattern_id: int) -> dict[tuple[int, int], float]:
    """{(size_id, measurement_type_id): value_cm}."""
    return {(r[0], r[1]): r[2] for r in conn.execute(
        "SELECT size_id, measurement_type_id, value_cm FROM pattern_measurements "
        "WHERE pattern_id = ?", (pattern_id,))}


def chart_columns(conn: sqlite3.Connection, pattern_id: int) -> list[dict]:
    """Measurement types used in the pattern's chart, in display order."""
    used = {r[0] for r in conn.execute(
        "SELECT DISTINCT measurement_type_id FROM pattern_measurements WHERE pattern_id = ?",
        (pattern_id,))}
    return [m for m in list_measurement_types(conn, include_hidden=True) if m["id"] in used]


def set_chart(conn: sqlite3.Connection, pattern_id: int,
              values: Mapping[tuple[int, int], float]) -> None:
    """Replace the chart. Every size must be one of the pattern's sizes and every value
    positive, else ValidationError. Call inside a transaction (after set_pattern_sizes)."""
    sizes = set(pattern_size_ids(conn, pattern_id))
    mtypes = {r[0] for r in conn.execute("SELECT id FROM measurement_types")}
    for (size_id, mtype_id), value in values.items():
        if size_id not in sizes:
            raise ValidationError("chart row for a size the pattern doesn't have")
        if mtype_id not in mtypes:
            raise ValidationError("unknown measurement type")
        if not value or value <= 0:
            raise ValidationError("measurement must be positive")
    conn.execute("DELETE FROM pattern_measurements WHERE pattern_id = ?", (pattern_id,))
    conn.executemany(
        "INSERT INTO pattern_measurements (pattern_id, size_id, measurement_type_id, value_cm) "
        "VALUES (?, ?, ?, ?)",
        [(pattern_id, s, m, float(v)) for (s, m), v in values.items()])


def chart_table(conn: sqlite3.Connection, pattern_id: int) -> dict | None:
    """Detail-page chart: {columns: [mtype], rows: [{size, system, values: [cm|None]}]}
    for the pattern's sizes that have at least one value; None if the chart is empty."""
    chart = get_chart(conn, pattern_id)
    if not chart:
        return None
    columns = chart_columns(conn, pattern_id)
    rows = []
    for group in sizes_by_system(conn, [pattern_id])[pattern_id]:
        for size in group["selected"]:
            values = [chart.get((size["id"], m["id"])) for m in columns]
            if any(v is not None for v in values):
                rows.append({"size": size, "system": group["system"], "values": values})
    return {"columns": columns, "rows": rows}


# --- "fits my measurements" ----------------------------------------------------------------

def fit_subquery(measurements: Mapping[int, float],
                 tolerance_cm: float = DEFAULT_TOLERANCE_CM) -> tuple[str, list]:
    """SQL selecting (pattern_id, size_id) of every size whose chart matches *all* the
    given measurements ({measurement_type_id: cm}) within ±tolerance (inclusive)."""
    if not measurements:
        raise ValueError("no measurements")
    tol = abs(tolerance_cm) + FIT_EPSILON_CM
    conds, params = [], []
    for mtype_id, value in measurements.items():
        conds.append("(measurement_type_id = ? AND value_cm BETWEEN ? AND ?)")
        params.extend([mtype_id, value - tol, value + tol])
    # The primary key makes (pattern, size, type) unique, so counting the matching rows
    # per size tells whether every measurement matched.
    sql = ("SELECT pattern_id, size_id FROM pattern_measurements WHERE "
           + " OR ".join(conds)
           + " GROUP BY pattern_id, size_id HAVING count(*) = ?")
    params.append(len(measurements))
    return sql, params


def charted_subquery(mtype_ids: Iterable[int]) -> tuple[str, list]:
    """SQL selecting the ids of patterns with at least one size whose chart has a value
    for every given measurement type (patterns the fit filter can judge)."""
    ids = sorted(set(mtype_ids))
    if not ids:
        raise ValueError("no measurement types")
    sql = (f"SELECT DISTINCT pattern_id FROM (SELECT pattern_id FROM pattern_measurements "
           f"WHERE measurement_type_id IN ({placeholders(ids)}) "
           f"GROUP BY pattern_id, size_id HAVING count(*) = ?)")
    return sql, [*ids, len(ids)]


def fitting_sizes(conn: sqlite3.Connection, pattern_ids: Iterable[int],
                  measurements: Mapping[int, float],
                  tolerance_cm: float = DEFAULT_TOLERANCE_CM) -> dict[int, list[str]]:
    """{pattern_id: [size label, …]} of the sizes that fit, in size order (patterns
    without a fitting size are left out). Labels of sizes from several systems are
    prefixed with the system name."""
    ids = list(pattern_ids)
    if not ids or not measurements:
        return {}
    sql, params = fit_subquery(measurements, tolerance_cm)
    rows = conn.execute(
        f"SELECT f.pattern_id, s.system_id, s.ordinal, s.label FROM ({sql}) f "
        f"JOIN sizes s ON s.id = f.size_id WHERE f.pattern_id IN ({placeholders(ids)})",
        [*params, *ids]).fetchall()
    systems = {s["id"]: (i, s["display_name"])
               for i, s in enumerate(list_systems(conn, include_hidden=True))}
    per_pattern: dict[int, list] = {}
    for pid, system_id, ordinal, label in rows:
        order = systems.get(system_id, (len(systems), ""))[0]
        per_pattern.setdefault(pid, []).append((order, ordinal, system_id, label))
    out: dict[int, list[str]] = {}
    for pid, items in per_pattern.items():
        items.sort()
        if len({it[2] for it in items}) > 1:
            out[pid] = [_("%(system)s %(sizes)s") % {
                "system": systems.get(it[2], (0, ""))[1], "sizes": it[3]} for it in items]
        else:
            out[pid] = [it[3] for it in items]
    return out
