"""The library query (SPEC §6.1): search, filters, sorting and pagination.

`LibraryFilters.from_params` parses the query string of `/` leniently (invalid values
are ignored, never an error) and `to_params` writes the canonical form back, so links
(next page, "no size chart", removing one filter) keep the rest of the state.

Facet semantics: values within garment type, audience and size are combined with OR,
general tags with AND; all facets (and the search terms) are combined with AND.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from decimal import Decimal

from robeward import search
from robeward import sizes as sizes_mod
from robeward.i18n import N_, parse_decimal_input
from robeward.models.common import placeholders

PAGE_SIZE = 48
MAX_TOLERANCE_CM = 50.0
MAX_MEASUREMENT_CM = 400.0
MAX_IDS = 200
MAX_ID = 2**63 - 1  # SQLite INTEGER

# sort key -> (label msgid, ORDER BY clause on `p`)
SORTS: dict[str, tuple[str, str]] = {
    "added": (N_("Recently added"), "p.created_at DESC, p.id DESC"),
    "name": (N_("Name"), "p.name COLLATE LOCALE, p.id"),
    "designer": (N_("Designer"), "p.designer IS NULL, p.designer COLLATE LOCALE, "
                                 "p.name COLLATE LOCALE, p.id"),
    "updated": (N_("Recently updated"), "p.updated_at DESC, p.id DESC"),
    "rating": (N_("Rating"), "p.rating IS NULL, p.rating DESC, p.name COLLATE LOCALE, p.id"),
    "fabric": (N_("Fabric needed"), "p.fabric_length_max_m IS NULL, p.fabric_length_max_m, "
                                    "p.name COLLATE LOCALE, p.id"),
}
DEFAULT_SORT = "added"
MADE_VALUES = ("yes", "no")
MEASUREMENT_PREFIX = "m_"


def _int(value: str | None, lo: int | None = None, hi: int | None = None) -> int | None:
    try:
        n = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    if (lo is not None and n < lo) or (hi is not None and n > hi):
        return None
    return n


def _ids(values: list[str]) -> list[int]:
    out: list[int] = []
    for v in values[:MAX_IDS]:
        n = _int(v, 1, MAX_ID)
        if n is not None and n not in out:
            out.append(n)
    return out


def _cm(value: str | None, hi: float) -> float | None:
    try:
        d = parse_decimal_input(value)
    except ValueError:
        return None
    if d is None or d < 0 or d > Decimal(str(hi)):
        return None
    return float(d)


def _num_param(value: float) -> str:
    return f"{value:g}"


@dataclass
class LibraryFilters:
    q: str = ""
    garment_types: list[int] = field(default_factory=list)
    audiences: list[int] = field(default_factory=list)
    tags: list[int] = field(default_factory=list)
    size_system: int | None = None
    sizes: list[int] = field(default_factory=list)
    fit: bool = False  # "fits my measurements" enabled
    measurements: dict[int, float] = field(default_factory=dict)  # mtype id -> cm
    tolerance_cm: float = sizes_mod.DEFAULT_TOLERANCE_CM
    no_chart: bool = False  # list the patterns the fit filter can't judge
    difficulty_min: int | None = None
    difficulty_max: int | None = None
    made: str | None = None  # "yes", "no" or None
    favorites: bool = False
    sort: str = DEFAULT_SORT
    page: int = 1

    @classmethod
    def from_params(cls, params) -> LibraryFilters:
        """From starlette QueryParams (or any mapping with getlist)."""
        def get(name: str) -> str | None:
            value = params.get(name)
            return value if value not in (None, "") else None

        f = cls()
        f.q = (params.get("q") or "")[:search.MAX_QUERY_LEN]
        f.garment_types = _ids(params.getlist("gt"))
        f.audiences = _ids(params.getlist("aud"))
        f.tags = _ids(params.getlist("tag"))
        f.size_system = _int(get("sys"), 1, MAX_ID)
        f.sizes = _ids(params.getlist("size"))
        f.fit = get("fit") == "1"
        for key in params:
            if key.startswith(MEASUREMENT_PREFIX):
                mtype = _int(key[len(MEASUREMENT_PREFIX):], 1, MAX_ID)
                value = _cm(params.get(key), MAX_MEASUREMENT_CM)
                if mtype is not None and value:
                    f.measurements[mtype] = value
        tol = _cm(get("tol"), MAX_TOLERANCE_CM)
        if tol is not None:
            f.tolerance_cm = tol
        f.no_chart = get("nochart") == "1"
        f.difficulty_min = _int(get("dmin"), 1, 5)
        f.difficulty_max = _int(get("dmax"), 1, 5)
        if (f.difficulty_min and f.difficulty_max
                and f.difficulty_min > f.difficulty_max):
            f.difficulty_min, f.difficulty_max = f.difficulty_max, f.difficulty_min
        made = get("made")
        f.made = made if made in MADE_VALUES else None
        f.favorites = get("fav") == "1"
        sort = get("sort")
        f.sort = sort if sort in SORTS else DEFAULT_SORT
        f.page = _int(get("page"), 1, 100_000) or 1
        return f

    # --- derived state

    @property
    def fit_active(self) -> bool:
        return self.fit and bool(self.measurements)

    @property
    def active_count(self) -> int:
        """Number of active filter groups (search and sort excluded)."""
        return sum([bool(self.garment_types), bool(self.audiences), bool(self.tags),
                    bool(self.size_system or self.sizes), self.fit_active,
                    bool(self.difficulty_min or self.difficulty_max), bool(self.made),
                    self.favorites])

    @property
    def is_filtered(self) -> bool:
        return bool(self.active_count or search.parse_query(self.q))

    def to_params(self, **changes) -> list[tuple[str, str]]:
        """Canonical query parameters (defaults omitted), e.g. for links."""
        f = replace(self, **changes) if changes else self
        out: list[tuple[str, str]] = []
        if f.q.strip():
            out.append(("q", f.q))
        out += [("gt", str(i)) for i in f.garment_types]
        out += [("aud", str(i)) for i in f.audiences]
        out += [("tag", str(i)) for i in f.tags]
        if f.size_system:
            out.append(("sys", str(f.size_system)))
        out += [("size", str(i)) for i in f.sizes]
        if f.fit:
            out.append(("fit", "1"))
        if f.fit or f.no_chart:
            out += [(f"{MEASUREMENT_PREFIX}{k}", _num_param(v))
                    for k, v in sorted(f.measurements.items())]
            if f.tolerance_cm != sizes_mod.DEFAULT_TOLERANCE_CM:
                out.append(("tol", _num_param(f.tolerance_cm)))
        if f.no_chart:
            out.append(("nochart", "1"))
        if f.difficulty_min:
            out.append(("dmin", str(f.difficulty_min)))
        if f.difficulty_max:
            out.append(("dmax", str(f.difficulty_max)))
        if f.made:
            out.append(("made", f.made))
        if f.favorites:
            out.append(("fav", "1"))
        if f.sort != DEFAULT_SORT:
            out.append(("sort", f.sort))
        if f.page > 1:
            out.append(("page", str(f.page)))
        return out


@dataclass
class LibraryPage:
    patterns: list[sqlite3.Row]
    total: int
    page: int
    has_more: bool
    fits: dict[int, list[str]]  # pattern id -> fitting size labels (fit filter active)
    no_chart_count: int | None  # patterns the fit filter can't judge (fit filter active)


def _where(conn: sqlite3.Connection, f: LibraryFilters) -> tuple[str, list]:
    conds = ["p.deleted_at IS NULL"]
    params: list = []

    found = search.search_condition(conn, f.q)
    if found:
        conds.append(found[0])
        params += found[1]

    for ids in (f.garment_types, f.audiences):  # OR within the facet
        if ids:
            conds.append(f"p.id IN (SELECT pattern_id FROM pattern_tags "
                         f"WHERE tag_id IN ({placeholders(ids)}))")
            params += ids
    if f.tags:  # AND: the pattern has every selected tag
        conds.append(f"p.id IN (SELECT pattern_id FROM pattern_tags WHERE tag_id IN "
                     f"({placeholders(f.tags)}) GROUP BY pattern_id HAVING count(*) = ?)")
        params += [*f.tags, len(f.tags)]

    size_ids = f.sizes
    if f.size_system and size_ids:  # ignore sizes of other systems
        size_ids = [r[0] for r in conn.execute(
            f"SELECT id FROM sizes WHERE system_id = ? AND id IN ({placeholders(size_ids)})",
            [f.size_system, *size_ids])]
    if size_ids:  # any of the sizes
        conds.append(f"p.id IN (SELECT pattern_id FROM pattern_sizes "
                     f"WHERE size_id IN ({placeholders(size_ids)}))")
        params += size_ids
    elif f.size_system:  # any size of the system
        conds.append("p.id IN (SELECT ps.pattern_id FROM pattern_sizes ps JOIN sizes s "
                     "ON s.id = ps.size_id WHERE s.system_id = ?)")
        params.append(f.size_system)

    if f.no_chart and f.measurements:
        sql, sql_params = sizes_mod.charted_subquery(f.measurements)
        conds.append(f"p.id NOT IN ({sql})")
        params += sql_params
    elif f.fit_active:
        sql, sql_params = sizes_mod.fit_subquery(f.measurements, f.tolerance_cm)
        conds.append(f"p.id IN (SELECT pattern_id FROM ({sql}))")
        params += sql_params

    if f.difficulty_min:
        conds.append("p.difficulty >= ?")
        params.append(f.difficulty_min)
    if f.difficulty_max:
        conds.append("p.difficulty <= ?")
        params.append(f.difficulty_max)
    if f.made:
        conds.append("p.is_made = ?")
        params.append(1 if f.made == "yes" else 0)
    if f.favorites:
        conds.append("p.is_favorite = 1")
    return " AND ".join(conds), params


def query(conn: sqlite3.Connection, f: LibraryFilters,
          page_size: int | None = None) -> LibraryPage:
    """One page (PAGE_SIZE by default) of matching patterns plus the totals the page
    shows."""
    page_size = page_size or PAGE_SIZE
    where, params = _where(conn, f)
    total = conn.execute(f"SELECT count(*) FROM patterns p WHERE {where}", params).fetchone()[0]
    order = SORTS.get(f.sort, SORTS[DEFAULT_SORT])[1]
    offset = (f.page - 1) * page_size
    rows = conn.execute(f"SELECT p.* FROM patterns p WHERE {where} ORDER BY {order} "
                        f"LIMIT ? OFFSET ?", [*params, page_size, offset]).fetchall()
    fits: dict[int, list[str]] = {}
    no_chart_count = None
    if f.fit_active and not f.no_chart:
        fits = sizes_mod.fitting_sizes(conn, [r["id"] for r in rows], f.measurements,
                                   f.tolerance_cm)
        nc_where, nc_params = _where(conn, replace(f, no_chart=True))
        no_chart_count = conn.execute(f"SELECT count(*) FROM patterns p WHERE {nc_where}",
                                      nc_params).fetchone()[0]
    return LibraryPage(patterns=rows, total=total, page=f.page,
                       has_more=offset + len(rows) < total, fits=fits,
                       no_chart_count=no_chart_count)


def library_is_empty(conn: sqlite3.Connection) -> bool:
    return conn.execute("SELECT NOT EXISTS (SELECT 1 FROM patterns "
                        "WHERE deleted_at IS NULL)").fetchone()[0] == 1


def tag_usage(conn: sqlite3.Connection) -> Mapping[int, int]:
    """{tag_id: number of active patterns using it}."""
    return {r[0]: r[1] for r in conn.execute(
        "SELECT pt.tag_id, count(*) FROM pattern_tags pt JOIN patterns p "
        "ON p.id = pt.pattern_id WHERE p.deleted_at IS NULL GROUP BY pt.tag_id")}
